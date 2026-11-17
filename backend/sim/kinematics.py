"""Forward and inverse kinematics of the fake robot, read from a URDF.

The fake robot uses this module to answer the controller's ``PositiveSolution`` and
``InverseSolution`` commands and to fill the pose and quaternion fields of its feedback
packets. The arm is described by Dobot's public CR3 URDF
(``third_party/dobot/ros-6axis/cr3_robot.urdf``).

Units and frames
----------------
* The public interface uses **degrees** and **millimetres**. Inside the module, as in
  the URDF, everything is in **radians** and **metres**; private names carry ``_rad``
  and ``_m``.
* The **base frame** is the frame of the first link of the chain (the URDF's root
  link). The **flange frame** is the frame of the last link. A **tool** pose is the
  tool frame expressed in the flange frame, and a **user** pose is the user frame
  expressed in the base frame, so the pose reported for joints ``q`` is
  ``inv(user) @ flange(q) @ tool``.
* A rotation matrix ``R`` of frame B expressed in frame A turns coordinates in B into
  coordinates in A: ``p_A = R @ p_B``. A 4x4 matrix is a homogeneous transform with the
  same meaning. All matrices are numpy arrays.
* Orientation angles ``(rx, ry, rz)`` follow an :class:`EulerConvention`. The default,
  ``XYZ_FIXED``, means ``R = Rz(rz) @ Ry(ry) @ Rx(rx)``: rotate about the fixed X axis,
  then the fixed Y axis, then the fixed Z axis. This is also the meaning of the ``rpy``
  attribute of a URDF ``<origin>``.
* Quaternions are ``(w, x, y, z)``, unit length, with ``w >= 0``.

Forward kinematics
------------------
Each revolute joint contributes ``origin @ rotation(axis, angle)``, where ``origin`` is
the constant transform of the joint's ``<origin>`` (with any fixed joints before it
folded in) and ``rotation`` is Rodrigues' formula about the joint's ``<axis>``. The six
products are chained from the base to the flange; fixed joints after the last revolute
joint are folded into a constant tip transform.

Inverse kinematics
------------------
The solver is numerical: damped least squares (Levenberg-Marquardt) on the
six-dimensional pose error, which is the position error of the tool frame and the
rotation vector of its orientation error, both expressed in the base frame. The
Jacobian is the analytic geometric Jacobian of the chain at the tool frame.

* Each step is ``V @ diag(s / (s**2 + damping)) @ U.T @ error``, from the singular
  value decomposition ``U @ diag(s) @ V.T`` of the Jacobian. The damping is the squared
  norm of the error, so far from the target the step is cautious and close to it the
  iteration becomes Newton's method. The decomposition is used instead of the normal
  equations because those square the condition number, which loses the weak direction
  of the Jacobian next to a singular configuration.
* Joint limits hold at every iteration: the seed is clamped into the limits before the
  first step and every iterate is clamped into them. A joint that rests on a limit
  while the error pushes it further out is held there for that step, and the other
  joints are solved without it.
* A single step never moves a joint by more than about 29 degrees, so the iteration
  walks away from the seed instead of jumping, and it never reaches a target by turning
  a joint a full 360 degrees as a shortcut.
* The error is allowed to rise from one step to the next. Next to a singular
  configuration the error falls only along a curved valley, and following it takes a
  step along the valley that leaves it, then steps that return to its floor. A descent
  is abandoned instead when the squared error has not improved by a tenth for several
  steps in a row.
* The first descent starts exactly at the clamped seed, and its result is returned when
  it converges. Only if it is abandoned does the solver restart, from a fixed sequence
  of offsets around the seed that grows from about 57 to 180 degrees per joint; of the
  solutions the restarts reach, the one with the smallest largest-joint difference from
  the seed is returned.
* ``max_iterations`` bounds the total number of steps over all descents.
* Nothing is random: the same arguments always give the same result.

Limits of the solver
--------------------
* "Nearest" means nearest among the solutions the solver reaches from the seed.
  Solutions are not enumerated in closed form, so the result is a valid solution near
  the seed but is not proved to be the nearest of all. Close to a singular
  configuration two solutions can lie within a few degrees of each other, and the one
  returned can be the slightly farther of the two.
* The solver is meant for seeds within a few tens of degrees of a solution. With a seed
  that has nothing to do with the target, a reachable pose can raise
  :class:`NoSolution`: every descent can end against a joint limit or in a local
  minimum of the error.
* At a singular configuration (elbow straight, wrist axes parallel, wrist above the
  base axis) the pose does not determine the joints uniquely. The solver still returns
  a joint vector that reproduces the pose, in more steps, and that vector need not be
  the one the pose was computed from.
* Tolerances below about 1e-9 mm or 1e-9 degrees are beyond double precision for an arm
  of this size and end in :class:`NoSolution`.

The module keeps no global state and does no input or output after
:meth:`ArmModel.from_urdf` has read the file. An :class:`ArmModel` is immutable, so its
methods may be called from several threads at once.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Self
from xml.etree import ElementTree

import numpy as np

__all__ = [
    "ArmModel",
    "EulerConvention",
    "KinematicsError",
    "ModelError",
    "NoSolution",
    "Pose",
    "euler_to_matrix",
    "matrix_to_euler",
    "matrix_to_quaternion",
    "quaternion_to_matrix",
]

_JOINT_COUNT = 6
_MM_PER_M = 1000.0

# Below this cosine of the middle angle the first and last orientation angles are no
# longer separately observable (gimbal lock), and the last one is reported as zero.
_GIMBAL_COSINE_LIMIT = 1e-12

# How far the product of a matrix with its transpose may differ from the identity
# before the public rotation helpers refuse the matrix.
_ROTATION_TOLERANCE = 1e-6

# Inverse kinematics: the solver stops at this fraction of the requested tolerances,
# so that a caller who checks the result with its own arithmetic, which rounds
# differently, still finds it inside them.
_TOLERANCE_MARGIN = 0.99
# Inverse kinematics: the largest change of any joint in one step.
_MAX_STEP_RAD = 0.5
# Inverse kinematics: the damping added to the squared singular values of the Jacobian
# is the squared error plus this floor. The floor only keeps the step finite when the
# error and a singular value are both zero; it is far below the square of any singular
# value that still carries information in double precision.
_DAMPING_FLOOR = 1e-16
# Inverse kinematics: a descent is abandoned when the squared error has stayed above
# this fraction of its best value for more than this many steps in a row.
_STALL_DECREASE = 0.9
_STALL_PATIENCE = 8
# Inverse kinematics: restarts, used only when the descent from the seed is abandoned.
# Restart ``k`` offsets joint ``j`` by ``spread_k * (2 * frac(k * weight_j) - 1)``. The
# weights are irrational, so the offsets spread evenly over the cube without any random
# numbers, and the spread grows geometrically from the first restart to the last.
_RESTART_COUNT = 8
_RESTART_SPREAD_FIRST_RAD = 1.0
_RESTART_SPREAD_LAST_RAD = math.pi
_RESTART_WEIGHTS = tuple(math.sqrt(prime) for prime in (2, 3, 5, 7, 11, 13))


class EulerConvention(Enum):
    """How three orientation angles ``(rx, ry, rz)`` map to a rotation matrix.

    Both conventions rotate about the fixed (non-moving) axes of the reference frame.
    """

    XYZ_FIXED = "xyz_fixed"
    """``R = Rz(rz) @ Ry(ry) @ Rx(rx)``: about fixed X, then fixed Y, then fixed Z."""

    ZYX_FIXED = "zyx_fixed"
    """``R = Rx(rx) @ Ry(ry) @ Rz(rz)``: about fixed Z, then fixed Y, then fixed X."""


@dataclass(frozen=True)
class Pose:
    """A position in millimetres and an orientation as three angles in degrees.

    The frame the pose is expressed in, and the convention of its angles, are those of
    the function it is passed to or returned from.
    """

    x_mm: float
    y_mm: float
    z_mm: float
    rx_deg: float
    ry_deg: float
    rz_deg: float

    def as_tuple(self) -> tuple[float, float, float, float, float, float]:
        """Return ``(x_mm, y_mm, z_mm, rx_deg, ry_deg, rz_deg)``."""
        return (self.x_mm, self.y_mm, self.z_mm, self.rx_deg, self.ry_deg, self.rz_deg)


class KinematicsError(Exception):
    """Base class for errors raised by this module."""


class ModelError(KinematicsError):
    """The URDF is not a six-joint serial chain this module can use."""


class NoSolution(KinematicsError):
    """Inverse kinematics found no joint vector inside the limits for the pose."""


def euler_to_matrix(
    rx_deg: float,
    ry_deg: float,
    rz_deg: float,
    convention: EulerConvention = EulerConvention.XYZ_FIXED,
) -> np.ndarray:
    """Return the 3x3 rotation matrix of three orientation angles in degrees.

    The matrix expresses the rotated frame in the reference frame the angles are
    measured in. See :class:`EulerConvention` for the order of the rotations. Raises
    ``ValueError`` if an angle is not a finite number.
    """
    angles_deg = _finite_vector((rx_deg, ry_deg, rz_deg), 3, "the orientation angles")
    rx_rad, ry_rad, rz_rad = np.radians(angles_deg).tolist()
    return _rotation_from_euler_rad(rx_rad, ry_rad, rz_rad, convention)


def matrix_to_euler(
    rotation: np.ndarray,
    convention: EulerConvention = EulerConvention.XYZ_FIXED,
) -> tuple[float, float, float]:
    """Return the orientation angles ``(rx, ry, rz)`` in degrees of a rotation matrix.

    ``rotation`` is a 3x3 matrix expressing the rotated frame in the reference frame.
    The result reproduces it, ``euler_to_matrix(rx, ry, rz, convention) == rotation``,
    with ``rx`` and ``rz`` in (-180, 180] and ``ry`` in [-90, 90]. At gimbal lock
    (``ry = +/-90`` degrees) the matrix defines only a combination of ``rx`` and
    ``rz``; ``rz`` is then returned as 0 and ``rx`` carries the whole remaining
    rotation. Raises ``ValueError`` if ``rotation`` is not a 3x3 rotation matrix.
    """
    return _euler_deg_from_rows(_rotation_rows(rotation), convention)


def matrix_to_quaternion(rotation: np.ndarray) -> tuple[float, float, float, float]:
    """Return the unit quaternion ``(w, x, y, z)``, ``w >= 0``, of a rotation matrix.

    ``rotation`` is a 3x3 matrix expressing the rotated frame in the reference frame,
    and the quaternion describes the same rotation. Raises ``ValueError`` if
    ``rotation`` is not a 3x3 rotation matrix.
    """
    return _quaternion_from_rows(_rotation_rows(rotation))


def quaternion_to_matrix(quaternion_wxyz: Sequence[float]) -> np.ndarray:
    """Return the 3x3 rotation matrix of a quaternion given as ``(w, x, y, z)``.

    The matrix expresses the rotated frame in the reference frame. The quaternion need
    not have unit length: it is normalised first, and ``q`` and ``-q`` give the same
    matrix. Raises ``ValueError`` if it is not four finite numbers or is zero.
    """
    w, x, y, z = _finite_vector(quaternion_wxyz, 4, "quaternion_wxyz").tolist()
    norm = math.sqrt(w * w + x * x + y * y + z * z)
    if norm == 0.0:
        raise ValueError("quaternion_wxyz must not be zero")
    w, x, y, z = w / norm, x / norm, y / norm, z / norm
    return np.array(
        [
            [1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - w * z), 2.0 * (x * z + w * y)],
            [2.0 * (x * y + w * z), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - w * x)],
            [2.0 * (x * z - w * y), 2.0 * (y * z + w * x), 1.0 - 2.0 * (x * x + y * y)],
        ]
    )


@dataclass(frozen=True)
class _Chain:
    """A six-joint serial chain as read from a URDF, in radians and metres.

    ``origins_m[i]`` is the constant 4x4 transform of the frame joint ``i`` rotates in,
    expressed in the frame it is attached to (the previous joint's rotated frame, or
    the base frame for the first joint). ``axes[i]`` is the unit rotation axis of joint
    ``i`` in its own frame. ``tip_m`` is the constant 4x4 transform of the flange frame
    expressed in the last joint's rotated frame.
    """

    joint_names: tuple[str, ...]
    limits_rad: tuple[tuple[float, float], ...]
    origins_m: np.ndarray
    axes: np.ndarray
    tip_m: np.ndarray


@dataclass(frozen=True)
class _Goal:
    """One inverse-kinematics problem, in radians and metres.

    ``target_m`` is the wanted 4x4 tool frame expressed in the base frame. ``tip_m`` is
    the 4x4 tool frame expressed in the last joint's rotated frame, or None if the two
    coincide. The tolerances are the largest accepted distance between the tool-frame
    origins and the largest accepted angle between the tool-frame orientations.
    """

    target_m: np.ndarray
    tip_m: np.ndarray | None
    position_tolerance_m: float
    orientation_tolerance_rad: float


class ArmModel:
    """A six-joint serial arm read from a URDF.

    Joint angles are in degrees and lengths in millimetres at every public method. The
    base frame is the frame of the URDF's root link and the flange frame is the frame
    of its last link. Instances are immutable and safe to share between threads.
    """

    def __init__(
        self,
        chain: _Chain,
        *,
        convention: EulerConvention = EulerConvention.XYZ_FIXED,
    ) -> None:
        """Build the model from a parsed chain. Use :meth:`from_urdf` instead."""
        if not isinstance(convention, EulerConvention):
            raise TypeError(f"not an EulerConvention: {convention!r}")
        self._convention = convention
        self._joint_names = chain.joint_names
        self._limits_deg = tuple(
            (math.degrees(lower_rad), math.degrees(upper_rad))
            for lower_rad, upper_rad in chain.limits_rad
        )
        limits_rad = np.array(chain.limits_rad)
        self._lower_rad = _frozen(limits_rad[:, 0])
        self._upper_rad = _frozen(limits_rad[:, 1])
        self._axes = _frozen(chain.axes)
        # Rodrigues' formula for joint i is I + sin(q) K + (1 - cos(q)) K @ K, where K
        # is the cross-product matrix of the joint's axis. Multiplying by the joint's
        # constant origin once, here, leaves three matrices per joint to add later.
        cross = np.zeros((_JOINT_COUNT, 4, 4))
        cross[:, 0, 1] = -chain.axes[:, 2]
        cross[:, 0, 2] = chain.axes[:, 1]
        cross[:, 1, 0] = chain.axes[:, 2]
        cross[:, 1, 2] = -chain.axes[:, 0]
        cross[:, 2, 0] = -chain.axes[:, 1]
        cross[:, 2, 1] = chain.axes[:, 0]
        self._origins_m = _frozen(chain.origins_m)
        self._origins_sine_m = _frozen(chain.origins_m @ cross)
        self._origins_versine_m = _frozen(chain.origins_m @ cross @ cross)
        tip_is_identity = np.array_equal(chain.tip_m, np.eye(4))
        self._tip_m = None if tip_is_identity else _frozen(chain.tip_m)
        restarts = np.arange(1, _RESTART_COUNT + 1)
        growth = _RESTART_SPREAD_LAST_RAD / _RESTART_SPREAD_FIRST_RAD
        exponents = (restarts - 1) / (_RESTART_COUNT - 1)
        spreads_rad = _RESTART_SPREAD_FIRST_RAD * growth**exponents
        fractions = np.modf(np.outer(restarts, _RESTART_WEIGHTS))[0]
        offsets_rad = spreads_rad[:, None] * (2.0 * fractions - 1.0)
        self._restart_offsets_rad = _frozen(offsets_rad)

    @classmethod
    def from_urdf(
        cls,
        path: Path,
        *,
        convention: EulerConvention = EulerConvention.XYZ_FIXED,
    ) -> Self:
        """Read a six-joint serial arm from the URDF file at ``path``.

        The file is parsed with the standard library's XML parser, so it must be a
        trusted file. The chain is followed from the root link to the last link. It
        must contain exactly six revolute joints, each with
        ``<limit lower=... upper=...>`` in radians, and may contain fixed joints, which
        are folded into the neighbouring transforms. Lengths in the file are metres and
        angles radians; ``rpy`` is fixed-axis roll-pitch-yaw. ``convention`` is the
        meaning of the orientation angles of every :class:`Pose` this model takes or
        returns.

        Raises :class:`ModelError` if the file is not such a chain, and ``OSError`` if
        it cannot be read.
        """
        return cls(_read_chain(Path(path)), convention=convention)

    @property
    def joint_names(self) -> tuple[str, ...]:
        """The six joint names from the URDF, from the base to the flange."""
        return self._joint_names

    @property
    def joint_limits_deg(self) -> tuple[tuple[float, float], ...]:
        """Six ``(lower, upper)`` joint limits in degrees, from base to flange."""
        return self._limits_deg

    @property
    def convention(self) -> EulerConvention:
        """The meaning of the orientation angles of the poses of this model."""
        return self._convention

    def fk(
        self,
        joints_deg: Sequence[float],
        *,
        tool: Pose | None = None,
        user: Pose | None = None,
    ) -> Pose:
        """Return the pose of the tool frame expressed in the user frame.

        ``joints_deg`` are the six joint angles in degrees; they are not checked
        against the joint limits. ``tool`` is the tool frame in the flange frame
        (default: the flange itself) and ``user`` is the user frame in the base frame
        (default: the base), both in millimetres and degrees. The result is in
        millimetres and degrees, with the angles in this model's convention and in the
        ranges given by :func:`matrix_to_euler`. Raises ``ValueError`` if an argument
        is not six finite numbers.
        """
        matrix_m = self._tool_in_user_m(joints_deg, tool, user)
        x_mm, y_mm, z_mm = (matrix_m[:3, 3] * _MM_PER_M).tolist()
        rows = matrix_m[:3, :3].tolist()
        rx_deg, ry_deg, rz_deg = _euler_deg_from_rows(rows, self._convention)
        return Pose(x_mm, y_mm, z_mm, rx_deg, ry_deg, rz_deg)

    def fk_matrix(
        self,
        joints_deg: Sequence[float],
        *,
        tool: Pose | None = None,
        user: Pose | None = None,
    ) -> np.ndarray:
        """Return the 4x4 transform of the tool frame expressed in the user frame.

        The result equals ``inv(user) @ flange(joints) @ tool``, with the translation
        in millimetres. The arguments are those of :meth:`fk`: joint angles in degrees,
        tool and user poses in millimetres and degrees. Raises ``ValueError`` if an
        argument is not six finite numbers.
        """
        matrix = self._tool_in_user_m(joints_deg, tool, user)
        matrix[:3, 3] *= _MM_PER_M
        return matrix

    def fk_quaternion(
        self,
        joints_deg: Sequence[float],
        *,
        tool: Pose | None = None,
        user: Pose | None = None,
    ) -> tuple[float, float, float, float]:
        """Return the orientation of the tool frame in the user frame as a quaternion.

        The result is ``(w, x, y, z)``, unit length, with ``w >= 0``, and describes the
        same rotation as :meth:`fk_matrix`. The arguments are those of :meth:`fk`:
        joint angles in degrees, tool and user poses in millimetres and degrees. Raises
        ``ValueError`` if an argument is not six finite numbers.
        """
        matrix_m = self._tool_in_user_m(joints_deg, tool, user)
        return _quaternion_from_rows(matrix_m[:3, :3].tolist())

    def ik(
        self,
        pose: Pose,
        seed_deg: Sequence[float],
        *,
        tool: Pose | None = None,
        user: Pose | None = None,
        position_tolerance_mm: float = 1e-6,
        orientation_tolerance_deg: float = 1e-6,
        max_iterations: int = 200,
    ) -> tuple[float, float, float, float, float, float]:
        """Return six joint angles in degrees that put the tool frame at ``pose``.

        ``pose`` is the wanted pose of the tool frame expressed in the user frame, in
        millimetres and degrees with the angles in this model's convention; ``tool``
        and ``user`` are as in :meth:`fk`. ``seed_deg`` are six joint angles in degrees
        to start from; a seed outside the joint limits is first clamped into them.

        The result is always inside :attr:`joint_limits_deg` and is the solution
        nearest the seed among those the solver reaches from it; the module docstring
        describes the algorithm and what "nearest" can and cannot promise. It satisfies
        ``fk(result, tool=tool, user=user) == pose`` to within
        ``position_tolerance_mm`` (distance between the tool-frame origins) and
        ``orientation_tolerance_deg`` (angle of the rotation between the two
        orientations). ``max_iterations`` bounds the total number of solver steps.

        Raises :class:`NoSolution` if the solver does not converge within
        ``max_iterations``, and ``ValueError`` if an argument is not six finite
        numbers, a tolerance is not a positive finite number, or ``max_iterations`` is
        less than 1.
        """
        checked_deg = _finite_vector(seed_deg, _JOINT_COUNT, "seed_deg")
        seed_rad = self._clamp_rad(np.radians(checked_deg))
        for name, tolerance in (
            ("position_tolerance_mm", position_tolerance_mm),
            ("orientation_tolerance_deg", orientation_tolerance_deg),
        ):
            if not (math.isfinite(tolerance) and tolerance > 0.0):
                raise ValueError(f"{name} must be a positive finite number")
        if not max_iterations >= 1:
            raise ValueError("max_iterations must be at least 1")
        target_m = _pose_matrix_m(pose, self._convention, "pose")
        if user is not None:
            target_m = _pose_matrix_m(user, self._convention, "user") @ target_m
        margin = _TOLERANCE_MARGIN
        orientation_tolerance_rad = math.radians(orientation_tolerance_deg)
        goal = _Goal(
            target_m=target_m,
            tip_m=self._tip_with_tool_m(tool),
            position_tolerance_m=margin * position_tolerance_mm / _MM_PER_M,
            orientation_tolerance_rad=margin * orientation_tolerance_rad,
        )

        solution_rad, steps = self._descend(goal, seed_rad, max_iterations)
        if solution_rad is None:
            remaining = max_iterations - steps
            nearest_rad = math.inf
            for offset_rad in self._restart_offsets_rad:
                if remaining < 1:
                    break
                start_rad = self._clamp_rad(seed_rad + offset_rad)
                found_rad, steps = self._descend(goal, start_rad, remaining)
                remaining -= steps
                if found_rad is None:
                    continue
                distance_rad = float(np.abs(found_rad - seed_rad).max())
                if distance_rad < nearest_rad:
                    solution_rad, nearest_rad = found_rad, distance_rad
        if solution_rad is None:
            raise NoSolution(
                f"no joint angles inside the limits reach pose {pose.as_tuple()} "
                f"from seed {tuple(np.degrees(seed_rad).tolist())} "
                f"within {max_iterations} iterations"
            )
        j1_deg, j2_deg, j3_deg, j4_deg, j5_deg, j6_deg = (
            math.degrees(joint_rad) for joint_rad in solution_rad.tolist()
        )
        return (j1_deg, j2_deg, j3_deg, j4_deg, j5_deg, j6_deg)

    def _clamp_rad(self, joints_rad: np.ndarray) -> np.ndarray:
        """Return joint angles in radians moved into the joint limits."""
        return np.clip(joints_rad, self._lower_rad, self._upper_rad)

    def _joint_frames_m(self, joints_rad: np.ndarray) -> np.ndarray:
        """Return the six rotated joint frames, 4x4, in the base frame, in metres."""
        sines = np.sin(joints_rad)[:, None, None]
        versines = (1.0 - np.cos(joints_rad))[:, None, None]
        steps_m = self._origins_m + sines * self._origins_sine_m
        steps_m += versines * self._origins_versine_m
        frames_m = np.empty_like(steps_m)
        frames_m[0] = steps_m[0]
        for index in range(1, _JOINT_COUNT):
            np.matmul(frames_m[index - 1], steps_m[index], out=frames_m[index])
        return frames_m

    def _tip_with_tool_m(self, tool: Pose | None) -> np.ndarray | None:
        """Return the tool frame in the last joint's frame, in metres, or None.

        None means the tool frame and the last joint's rotated frame coincide.
        """
        if tool is None:
            return self._tip_m
        tool_m = _pose_matrix_m(tool, self._convention, "tool")
        return tool_m if self._tip_m is None else self._tip_m @ tool_m

    def _tool_in_user_m(
        self,
        joints_deg: Sequence[float],
        tool: Pose | None,
        user: Pose | None,
    ) -> np.ndarray:
        """Return a new 4x4 transform, in metres, of the tool frame in the user frame.

        The arguments are those of :meth:`fk`.
        """
        checked_deg = _finite_vector(joints_deg, _JOINT_COUNT, "joints_deg")
        tip_m = self._tip_with_tool_m(tool)
        last_m = self._joint_frames_m(np.radians(checked_deg))[-1]
        tool_m = last_m.copy() if tip_m is None else last_m @ tip_m
        if user is None:
            return tool_m
        user_m = _pose_matrix_m(user, self._convention, "user")
        return _rigid_inverse(user_m) @ tool_m

    def _descend(
        self,
        goal: _Goal,
        start_rad: np.ndarray,
        max_iterations: int,
    ) -> tuple[np.ndarray | None, int]:
        """Run one damped least-squares descent towards ``goal`` from ``start_rad``.

        ``start_rad`` must be inside the joint limits. Returns the joint angles in
        radians, or None if the descent was abandoned or ran out of iterations, and the
        number of steps taken.
        """
        joints_rad = start_rad
        best_cost = math.inf
        stalled = 0
        steps = 0
        while True:
            frames_m = self._joint_frames_m(joints_rad)
            tool_m = frames_m[-1] if goal.tip_m is None else frames_m[-1] @ goal.tip_m
            error = _pose_error(goal.target_m, tool_m)
            if (
                math.hypot(*error[:3].tolist()) <= goal.position_tolerance_m
                and math.hypot(*error[3:].tolist()) <= goal.orientation_tolerance_rad
            ):
                return joints_rad, steps
            cost = float(error @ error)
            if cost < _STALL_DECREASE * best_cost:
                best_cost, stalled = cost, 0
            else:
                stalled += 1
            if steps >= max_iterations or stalled > _STALL_PATIENCE:
                return None, steps
            jacobian = self._jacobian(frames_m, tool_m)
            # A joint resting on a limit that the error pushes further out is held
            # there: its column is removed, and the other joints do the best they can.
            downhill = jacobian.T @ error
            at_lower = (joints_rad <= self._lower_rad) & (downhill < 0.0)
            at_upper = (joints_rad >= self._upper_rad) & (downhill > 0.0)
            jacobian[:, at_lower | at_upper] = 0.0
            left, singular, right = np.linalg.svd(jacobian)
            gains = singular / (singular * singular + cost + _DAMPING_FLOOR)
            step_rad = right.T @ (gains * (left.T @ error))
            largest_rad = float(np.abs(step_rad).max())
            if largest_rad > _MAX_STEP_RAD:
                step_rad *= _MAX_STEP_RAD / largest_rad
            joints_rad = self._clamp_rad(joints_rad + step_rad)
            steps += 1

    def _jacobian(self, frames_m: np.ndarray, tool_m: np.ndarray) -> np.ndarray:
        """Return the 6x6 geometric Jacobian of the tool frame, in the base frame.

        Column ``i`` is the velocity of the tool-frame origin (rows 0-2, metres per
        radian) and the angular velocity of the tool frame (rows 3-5) per unit speed of
        joint ``i``. ``frames_m`` are the rotated joint frames and ``tool_m`` the tool
        frame, both expressed in the base frame, in metres.
        """
        axes = np.einsum("nij,nj->ni", frames_m[:, :3, :3], self._axes)
        arms_m = tool_m[:3, 3] - frames_m[:, :3, 3]
        jacobian = np.empty((6, _JOINT_COUNT))
        jacobian[0] = axes[:, 1] * arms_m[:, 2] - axes[:, 2] * arms_m[:, 1]
        jacobian[1] = axes[:, 2] * arms_m[:, 0] - axes[:, 0] * arms_m[:, 2]
        jacobian[2] = axes[:, 0] * arms_m[:, 1] - axes[:, 1] * arms_m[:, 0]
        jacobian[3:] = axes.T
        return jacobian


def _frozen(array: np.ndarray) -> np.ndarray:
    """Return a read-only float copy of ``array``."""
    copy = np.array(array, dtype=np.float64)
    copy.setflags(write=False)
    return copy


def _finite_vector(values: Sequence[float], length: int, name: str) -> np.ndarray:
    """Return ``values`` as a new float array, or raise ValueError.

    ``values`` must be a sequence of exactly ``length`` finite numbers.
    """
    try:
        vector = np.asarray(values)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name} must be {length} finite numbers") from error
    is_numeric = vector.shape == (length,) and vector.dtype.kind in "fiu"
    if not (is_numeric and np.isfinite(vector).all()):
        raise ValueError(f"{name} must be {length} finite numbers, got {values!r}")
    return vector.astype(np.float64)


def _wrap_deg(angle_deg: float) -> float:
    """Return the equivalent angle in (-180, 180] degrees."""
    wrapped_deg = math.remainder(angle_deg, 360.0)
    return 180.0 if wrapped_deg == -180.0 else wrapped_deg


def _rotation_rpy(roll_rad: float, pitch_rad: float, yaw_rad: float) -> np.ndarray:
    """Return ``Rz(yaw) @ Ry(pitch) @ Rx(roll)``, fixed-axis roll-pitch-yaw.

    This is the URDF meaning of ``rpy`` and the ``XYZ_FIXED`` convention.
    """
    cos_roll, sin_roll = math.cos(roll_rad), math.sin(roll_rad)
    cos_pitch, sin_pitch = math.cos(pitch_rad), math.sin(pitch_rad)
    cos_yaw, sin_yaw = math.cos(yaw_rad), math.sin(yaw_rad)
    return np.array(
        [
            [
                cos_pitch * cos_yaw,
                sin_roll * sin_pitch * cos_yaw - cos_roll * sin_yaw,
                cos_roll * sin_pitch * cos_yaw + sin_roll * sin_yaw,
            ],
            [
                cos_pitch * sin_yaw,
                sin_roll * sin_pitch * sin_yaw + cos_roll * cos_yaw,
                cos_roll * sin_pitch * sin_yaw - sin_roll * cos_yaw,
            ],
            [-sin_pitch, sin_roll * cos_pitch, cos_roll * cos_pitch],
        ]
    )


def _rotation_from_euler_rad(
    rx_rad: float,
    ry_rad: float,
    rz_rad: float,
    convention: EulerConvention,
) -> np.ndarray:
    """Return the 3x3 rotation matrix of three orientation angles in radians."""
    if convention is EulerConvention.XYZ_FIXED:
        return _rotation_rpy(rx_rad, ry_rad, rz_rad)
    if convention is EulerConvention.ZYX_FIXED:
        # Rx(rx) @ Ry(ry) @ Rz(rz) is the transpose of Rz(-rz) @ Ry(-ry) @ Rx(-rx).
        return np.ascontiguousarray(_rotation_rpy(-rx_rad, -ry_rad, -rz_rad).T)
    raise TypeError(f"not an EulerConvention: {convention!r}")


def _rotation_rows(rotation: np.ndarray) -> list[list[float]]:
    """Return a 3x3 rotation matrix as nested lists, or raise ValueError."""
    try:
        matrix = np.asarray(rotation, dtype=np.float64)
    except (TypeError, ValueError) as error:
        raise ValueError("rotation must be a 3x3 rotation matrix") from error
    if matrix.shape != (3, 3) or not np.isfinite(matrix).all():
        raise ValueError("rotation must be a 3x3 matrix of finite numbers")
    skew = float(np.abs(matrix @ matrix.T - np.eye(3)).max())
    if skew > _ROTATION_TOLERANCE or np.linalg.det(matrix) < 0.0:
        raise ValueError("rotation must be orthonormal with determinant +1")
    return matrix.tolist()


def _euler_deg_from_rows(
    rows: list[list[float]],
    convention: EulerConvention,
) -> tuple[float, float, float]:
    """Return ``(rx, ry, rz)`` in degrees of a rotation matrix given as nested lists.

    ``rx`` and ``rz`` are in (-180, 180] and ``ry`` is in [-90, 90].
    """
    if convention is EulerConvention.XYZ_FIXED:
        rx_rad, ry_rad, rz_rad = _euler_rpy_rad(rows)
    elif convention is EulerConvention.ZYX_FIXED:
        # The transpose of Rx(rx) @ Ry(ry) @ Rz(rz) is Rz(-rz) @ Ry(-ry) @ Rx(-rx).
        transposed = [list(column) for column in zip(*rows, strict=True)]
        rx_rad, ry_rad, rz_rad = (-angle for angle in _euler_rpy_rad(transposed))
    else:
        raise TypeError(f"not an EulerConvention: {convention!r}")
    rx_deg = _wrap_deg(math.degrees(rx_rad))
    rz_deg = _wrap_deg(math.degrees(rz_rad))
    return (rx_deg, math.degrees(ry_rad), rz_deg)


def _euler_rpy_rad(rows: list[list[float]]) -> tuple[float, float, float]:
    """Return ``(roll, pitch, yaw)`` in radians of a rotation matrix.

    The result satisfies ``rows == Rz(yaw) @ Ry(pitch) @ Rx(roll)``. Pitch is in
    [-pi/2, pi/2] and yaw in [-pi, pi]; roll may lie outside that range by up to pi
    and is wrapped by the caller. With c and s for cosine and sine, the matrix is::

        [cp*cy, sr*sp*cy - cr*sy, cr*sp*cy + sr*sy]
        [cp*sy, sr*sp*sy + cr*cy, cr*sp*sy - sr*cy]
        [-sp,   sr*cp,            cr*cp           ]

    Pitch and yaw come from the first column. Roll comes from one of two pairs of
    identities, the first giving ``roll - yaw`` and the second ``roll + yaw``::

        r01 - r12 =  (1 + sp) * sin(roll - yaw)
        r11 + r02 =  (1 + sp) * cos(roll - yaw)

        r01 + r12 = -(1 - sp) * sin(roll + yaw)
        r11 - r02 =  (1 - sp) * cos(roll + yaw)

    One pair always has a factor of at least 1, so the angles reproduce the matrix to
    rounding error everywhere, including at and next to gimbal lock, where the usual
    ``atan2(r21, r22)`` loses its accuracy.
    """
    (r00, r01, r02), (r10, r11, r12), (r20, _, _) = rows
    cos_pitch = math.hypot(r00, r10)
    pitch_rad = math.atan2(-r20, cos_pitch)
    yaw_rad = math.atan2(r10, r00) if cos_pitch > _GIMBAL_COSINE_LIMIT else 0.0
    if r20 <= 0.0:
        roll_rad = yaw_rad + math.atan2(r01 - r12, r11 + r02)
    else:
        roll_rad = math.atan2(-(r01 + r12), r11 - r02) - yaw_rad
    return roll_rad, pitch_rad, yaw_rad


def _quaternion_from_rows(rows: list[list[float]]) -> tuple[float, float, float, float]:
    """Return the unit quaternion ``(w, x, y, z)``, ``w >= 0``, of a rotation matrix.

    The component with the largest magnitude is computed first, from the diagonal, and
    the other three from it, which keeps full accuracy for every rotation angle.
    """
    (r00, r01, r02), (r10, r11, r12), (r20, r21, r22) = rows
    trace = r00 + r11 + r22
    if trace > 0.0:
        w = 0.5 * math.sqrt(1.0 + trace)
        x = (r21 - r12) / (4.0 * w)
        y = (r02 - r20) / (4.0 * w)
        z = (r10 - r01) / (4.0 * w)
    elif r00 >= r11 and r00 >= r22:
        x = 0.5 * math.sqrt(1.0 + r00 - r11 - r22)
        w = (r21 - r12) / (4.0 * x)
        y = (r01 + r10) / (4.0 * x)
        z = (r02 + r20) / (4.0 * x)
    elif r11 >= r22:
        y = 0.5 * math.sqrt(1.0 - r00 + r11 - r22)
        w = (r02 - r20) / (4.0 * y)
        x = (r01 + r10) / (4.0 * y)
        z = (r12 + r21) / (4.0 * y)
    else:
        z = 0.5 * math.sqrt(1.0 - r00 - r11 + r22)
        w = (r10 - r01) / (4.0 * z)
        x = (r02 + r20) / (4.0 * z)
        y = (r12 + r21) / (4.0 * z)
    norm = math.copysign(math.sqrt(w * w + x * x + y * y + z * z), w)
    return w / norm, x / norm, y / norm, z / norm


def _pose_matrix_m(pose: Pose, convention: EulerConvention, name: str) -> np.ndarray:
    """Return the 4x4 transform, in metres, of a pose in millimetres and degrees."""
    if not isinstance(pose, Pose):
        raise TypeError(f"{name} must be a Pose, got {pose!r}")
    values = _finite_vector(pose.as_tuple(), 6, name).tolist()
    x_mm, y_mm, z_mm, rx_deg, ry_deg, rz_deg = values
    matrix_m = np.eye(4)
    matrix_m[:3, :3] = _rotation_from_euler_rad(
        math.radians(rx_deg),
        math.radians(ry_deg),
        math.radians(rz_deg),
        convention,
    )
    matrix_m[:3, 3] = (x_mm / _MM_PER_M, y_mm / _MM_PER_M, z_mm / _MM_PER_M)
    return matrix_m


def _rigid_inverse(matrix: np.ndarray) -> np.ndarray:
    """Return the inverse of a 4x4 rigid transform."""
    inverse = np.eye(4)
    inverse[:3, :3] = matrix[:3, :3].T
    inverse[:3, 3] = -matrix[:3, :3].T @ matrix[:3, 3]
    return inverse


def _pose_error(target_m: np.ndarray, current_m: np.ndarray) -> np.ndarray:
    """Return the six-vector that takes the current frame to the target frame.

    Both frames are 4x4 transforms in the base frame, in metres. Elements 0-2 are the
    position difference in metres. Elements 3-5 are the rotation vector, in radians, of
    ``target @ current.T``, the rotation that turns the current orientation into the
    target orientation. Both halves are expressed in the base frame.
    """
    error = np.empty(6)
    error[:3] = target_m[:3, 3] - current_m[:3, 3]
    turn = target_m[:3, :3] @ current_m[:3, :3].T
    w, x, y, z = _quaternion_from_rows(turn.tolist())
    sine_half = math.sqrt(x * x + y * y + z * z)
    # The rotation vector is (angle / sin(angle / 2)) * (x, y, z), and the factor tends
    # to 2 as the angle tends to 0.
    scale = 2.0 * math.atan2(sine_half, w) / sine_half if sine_half > 1e-12 else 2.0
    error[3:] = (scale * x, scale * y, scale * z)
    return error


def _read_chain(path: Path) -> _Chain:
    """Read the serial chain of a URDF file; see :meth:`ArmModel.from_urdf`."""
    try:
        robot = ElementTree.parse(path).getroot()
    except ElementTree.ParseError as error:
        raise ModelError(f"{path} is not well-formed XML: {error}") from error
    if robot.tag != "robot":
        raise ModelError(f"{path} is not a URDF: its root element is <{robot.tag}>")

    joints = robot.findall("joint")
    joints_by_parent: dict[str, list[tuple[ElementTree.Element, str]]] = {}
    child_links: set[str] = set()
    for joint in joints:
        name = _joint_name(joint)
        parent, child = joint.find("parent"), joint.find("child")
        parent_link = None if parent is None else parent.get("link")
        child_link = None if child is None else child.get("link")
        if not parent_link or not child_link:
            raise ModelError(f"{path}: joint {name!r} has no parent or child link")
        if child_link in child_links:
            raise ModelError(f"{path}: link {child_link!r} is the child of two joints")
        child_links.add(child_link)
        joints_by_parent.setdefault(parent_link, []).append((joint, child_link))
    roots = [link for link in joints_by_parent if link not in child_links]
    if len(roots) != 1:
        raise ModelError(f"{path}: expected one root link, found {len(roots)}")

    names: list[str] = []
    limits_rad: list[tuple[float, float]] = []
    origins_m: list[np.ndarray] = []
    axes: list[np.ndarray] = []
    pending_m = np.eye(4)
    link = roots[0]
    followed = 0
    while link in joints_by_parent:
        if len(joints_by_parent[link]) != 1:
            raise ModelError(f"{path}: the chain branches at link {link!r}")
        ((joint, link),) = joints_by_parent[link]
        name = _joint_name(joint)
        kind = joint.get("type")
        pending_m = pending_m @ _origin_m(path, joint)
        if kind == "revolute":
            names.append(name)
            limits_rad.append(_limits_rad(path, joint))
            axes.append(_axis(path, joint))
            origins_m.append(pending_m)
            pending_m = np.eye(4)
        elif kind != "fixed":
            raise ModelError(f"{path}: joint {name!r} has unsupported type {kind!r}")
        followed += 1
    if followed != len(joints):
        raise ModelError(f"{path}: not every joint is part of one serial chain")
    if len(names) != _JOINT_COUNT:
        raise ModelError(f"{path}: {len(names)} revolute joints, expected six")
    return _Chain(
        joint_names=tuple(names),
        limits_rad=tuple(limits_rad),
        origins_m=np.array(origins_m),
        axes=np.array(axes),
        tip_m=pending_m,
    )


def _joint_name(joint: ElementTree.Element) -> str:
    """Return the name of a URDF joint element, for the model and for messages."""
    return joint.get("name", "(unnamed)")


def _numbers(
    path: Path,
    joint: ElementTree.Element,
    tag: str,
    attribute: str,
    count: int,
    default: str | None,
) -> list[float]:
    """Return the ``count`` numbers in ``<tag attribute="...">`` of a URDF joint.

    ``default`` is the text to use when the element or the attribute is absent; None
    means the attribute is required. Raises :class:`ModelError` if it is missing, is
    not numeric, or does not hold exactly ``count`` finite numbers.
    """
    where = f"{path}: joint {_joint_name(joint)!r}: <{tag} {attribute}=...>"
    element = joint.find(tag)
    text = default if element is None else element.get(attribute, default)
    if text is None:
        raise ModelError(f"{where} is missing")
    try:
        values = [float(part) for part in text.split()]
    except ValueError as error:
        raise ModelError(f"{where} is not numeric: {text!r}") from error
    if len(values) != count or not all(math.isfinite(value) for value in values):
        raise ModelError(f"{where} needs {count} finite number(s), found {text!r}")
    return values


def _origin_m(path: Path, joint: ElementTree.Element) -> np.ndarray:
    """Return the 4x4 transform, in metres, of a URDF joint's ``<origin>``.

    It is the joint's frame expressed in the frame of its parent link; ``xyz`` is in
    metres and ``rpy`` is fixed-axis roll-pitch-yaw in radians, both zero by default.
    """
    roll_rad, pitch_rad, yaw_rad = _numbers(path, joint, "origin", "rpy", 3, "0 0 0")
    origin_m = np.eye(4)
    origin_m[:3, :3] = _rotation_rpy(roll_rad, pitch_rad, yaw_rad)
    origin_m[:3, 3] = _numbers(path, joint, "origin", "xyz", 3, "0 0 0")
    return origin_m


def _axis(path: Path, joint: ElementTree.Element) -> np.ndarray:
    """Return the unit rotation axis of a URDF joint in the joint's own frame.

    The URDF default is the X axis.
    """
    axis = np.array(_numbers(path, joint, "axis", "xyz", 3, "1 0 0"))
    length = float(np.linalg.norm(axis))
    if length == 0.0:
        raise ModelError(f"{path}: joint {_joint_name(joint)!r} has a zero axis")
    return axis / length


def _limits_rad(path: Path, joint: ElementTree.Element) -> tuple[float, float]:
    """Return the ``(lower, upper)`` limits, in radians, of a URDF revolute joint."""
    (lower_rad,) = _numbers(path, joint, "limit", "lower", 1, None)
    (upper_rad,) = _numbers(path, joint, "limit", "upper", 1, None)
    if lower_rad >= upper_rad:
        name = _joint_name(joint)
        raise ModelError(f"{path}: joint {name!r} has an empty range of motion")
    return lower_rad, upper_rad
