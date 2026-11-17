# Interface: `backend/sim/kinematics.py`

Fixed by the orchestrator. The fake robot uses this module to answer `PositiveSolution` and
`InverseSolution` and to fill the pose and quaternion fields of the feedback packet.

Angles are degrees and lengths are millimetres at this interface. Internally the URDF is in
radians and metres.

```python
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

import numpy as np


class EulerConvention(Enum):
    """How (rx, ry, rz) map to a rotation matrix."""
    XYZ_FIXED = "xyz_fixed"   # R = Rz(rz) @ Ry(ry) @ Rx(rx); rotations about fixed axes X, then Y, then Z
    ZYX_FIXED = "zyx_fixed"   # R = Rx(rx) @ Ry(ry) @ Rz(rz); rotations about fixed axes Z, then Y, then X


@dataclass(frozen=True)
class Pose:
    """A position and orientation. Position in mm, orientation as three angles in degrees."""
    x_mm: float
    y_mm: float
    z_mm: float
    rx_deg: float
    ry_deg: float
    rz_deg: float

    def as_tuple(self) -> tuple[float, float, float, float, float, float]: ...


class KinematicsError(Exception):
    """Base class for errors raised by this module."""


class ModelError(KinematicsError):
    """The URDF is not a six-joint serial chain this module can use."""


class NoSolution(KinematicsError):
    """Inverse kinematics found no joint vector inside the limits for the requested pose."""


def euler_to_matrix(rx_deg: float, ry_deg: float, rz_deg: float,
                    convention: EulerConvention = EulerConvention.XYZ_FIXED) -> np.ndarray: ...   # 3x3
def matrix_to_euler(rotation: np.ndarray,
                    convention: EulerConvention = EulerConvention.XYZ_FIXED) -> tuple[float, float, float]: ...
def matrix_to_quaternion(rotation: np.ndarray) -> tuple[float, float, float, float]: ...          # (w, x, y, z), unit, w >= 0
def quaternion_to_matrix(quaternion_wxyz: Sequence[float]) -> np.ndarray: ...                      # 3x3


class ArmModel:
    """A six-joint serial arm read from a URDF."""

    @classmethod
    def from_urdf(cls, path: Path, *,
                  convention: EulerConvention = EulerConvention.XYZ_FIXED) -> "ArmModel": ...

    @property
    def joint_names(self) -> tuple[str, ...]: ...                       # six names, base to flange
    @property
    def joint_limits_deg(self) -> tuple[tuple[float, float], ...]: ...  # six (lower, upper) pairs
    @property
    def convention(self) -> EulerConvention: ...

    def fk(self, joints_deg: Sequence[float], *,
           tool: Pose | None = None, user: Pose | None = None) -> Pose: ...
    def fk_matrix(self, joints_deg: Sequence[float], *,
                  tool: Pose | None = None, user: Pose | None = None) -> np.ndarray: ...   # 4x4, mm
    def fk_quaternion(self, joints_deg: Sequence[float], *,
                      tool: Pose | None = None, user: Pose | None = None) -> tuple[float, float, float, float]: ...
    def ik(self, pose: Pose, seed_deg: Sequence[float], *,
           tool: Pose | None = None, user: Pose | None = None,
           position_tolerance_mm: float = 1e-6, orientation_tolerance_deg: float = 1e-6,
           max_iterations: int = 200) -> tuple[float, float, float, float, float, float]: ...
```

Semantics:

- `fk` returns the pose of the tool frame expressed in the user frame. With `tool=None` the tool
  frame is the flange (the last link of the URDF). With `user=None` the user frame is the robot base.
  A `tool` pose is the tool frame expressed in the flange frame; a `user` pose is the user frame
  expressed in the base frame. So `fk_matrix(q, tool=T, user=U) == inv(U) @ flange(q) @ T`.
- `ik` returns the solution closest to `seed_deg` (smallest largest-joint difference among the
  solutions it converges to from that seed), always inside `joint_limits_deg`. It never wraps a
  joint by 360 degrees to get there. It raises `NoSolution` if it does not converge.
- Functions take any sequence of six finite floats and raise `ValueError` otherwise.
- The module is pure: no global state, no I/O after `from_urdf`, safe to call from several threads.
