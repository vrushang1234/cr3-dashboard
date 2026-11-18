"""Rotation mathematics for straight lines and Cartesian steps (motion.md 14.1).

Pure Python; standard library only; no state. Angles are in degrees. A matrix is three row tuples
``R[row][column]`` and expresses the rotated frame in the reference frame. Quaternions are
``(w, x, y, z)``.

The two angle conventions are those of ``preflight.md`` C13:

- ``xyz_fixed``: ``R = Rz(rz) Ry(ry) Rx(rx)``
- ``zyx_fixed``: ``R = Rx(rx) Ry(ry) Rz(rz)``

``Log`` and ``Exp`` map between a rotation matrix and its rotation vector. ``Log`` always returns
an angle in [0, 180] deg, so an interpolation takes the shorter way round.

Every function raises ``ValueError`` for a non-finite number, a malformed matrix or vector, or an
unknown convention or axis. This module is independent of ``backend.tools.rotation`` (the
preflight's helper), which ``backend.control`` may not import (``docs/architecture/README.md``).
"""

import math
from collections.abc import Sequence
from typing import Literal

__all__ = [
    "Convention",
    "Matrix",
    "Quaternion",
    "Vector",
    "angle_between_deg",
    "axis_rotation",
    "euler_to_matrix",
    "euler_to_quaternion",
    "interpolate",
    "matrix_to_euler",
    "multiply",
    "quaternion_distance",
    "rotate",
    "transpose",
]

Convention = Literal["xyz_fixed", "zyx_fixed"]
Vector = tuple[float, float, float]
Matrix = tuple[Vector, Vector, Vector]
Quaternion = tuple[float, float, float, float]

_CONVENTIONS: frozenset[str] = frozenset({"xyz_fixed", "zyx_fixed"})
# motion.md 14.1 gives 1 - 1e-9; the lead's rulings (BOARD.md, 38 to 40) narrow it to
# 1 - 1e-12 (a band of about 0.00008 deg around ry = +/-90), so the gimbal-lock rule
# reproduces the matrix more closely.
_GIMBAL_SINE: float = 1.0 - 1e-12  # abs(sin ry) above this is gimbal lock


# --------------------------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------------------------


def _finite(value: float, name: str) -> float:
    """``value`` as a finite float, or ``ValueError``."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number, not a bool")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {number!r}")
    return number


def _vector(values: Sequence[float], length: int, name: str) -> tuple[float, ...]:
    """``length`` finite floats, or ``ValueError``."""
    if isinstance(values, (str, bytes)):
        raise ValueError(f"{name} must be {length} numbers")
    try:
        items = list(values)
    except TypeError as exc:
        raise ValueError(f"{name} must be {length} numbers") from exc
    if len(items) != length:
        raise ValueError(f"{name} must be {length} numbers, got {len(items)}")
    return tuple(_finite(item, name) for item in items)


def _matrix(m: Sequence[Sequence[float]], name: str = "the matrix") -> Matrix:
    """A 3x3 matrix of finite floats as three row tuples, or ``ValueError``."""
    if isinstance(m, (str, bytes)):
        raise ValueError(f"{name} must be three rows of three numbers")
    try:
        rows = list(m)
    except TypeError as exc:
        raise ValueError(f"{name} must be three rows of three numbers") from exc
    if len(rows) != 3:
        raise ValueError(f"{name} must be three rows of three numbers")
    r0, r1, r2 = (_vector(row, 3, name) for row in rows)
    return (
        (r0[0], r0[1], r0[2]),
        (r1[0], r1[1], r1[2]),
        (r2[0], r2[1], r2[2]),
    )


def _convention(convention: str) -> str:
    if convention not in _CONVENTIONS:
        raise ValueError(f"unknown convention {convention!r}")
    return convention


# --------------------------------------------------------------------------------------------
# Matrices
# --------------------------------------------------------------------------------------------


def _multiply(a: Matrix, b: Matrix) -> Matrix:
    """``a b`` for validated matrices."""
    return (
        (
            a[0][0] * b[0][0] + a[0][1] * b[1][0] + a[0][2] * b[2][0],
            a[0][0] * b[0][1] + a[0][1] * b[1][1] + a[0][2] * b[2][1],
            a[0][0] * b[0][2] + a[0][1] * b[1][2] + a[0][2] * b[2][2],
        ),
        (
            a[1][0] * b[0][0] + a[1][1] * b[1][0] + a[1][2] * b[2][0],
            a[1][0] * b[0][1] + a[1][1] * b[1][1] + a[1][2] * b[2][1],
            a[1][0] * b[0][2] + a[1][1] * b[1][2] + a[1][2] * b[2][2],
        ),
        (
            a[2][0] * b[0][0] + a[2][1] * b[1][0] + a[2][2] * b[2][0],
            a[2][0] * b[0][1] + a[2][1] * b[1][1] + a[2][2] * b[2][1],
            a[2][0] * b[0][2] + a[2][1] * b[1][2] + a[2][2] * b[2][2],
        ),
    )


def _transpose(m: Matrix) -> Matrix:
    return (
        (m[0][0], m[1][0], m[2][0]),
        (m[0][1], m[1][1], m[2][1]),
        (m[0][2], m[1][2], m[2][2]),
    )


def _axis_rotation(axis: str, angle_deg: float) -> Matrix:
    """``Rx``, ``Ry`` or ``Rz`` of ``preflight.md`` C13 for a validated angle."""
    angle_rad = math.radians(angle_deg)
    c = math.cos(angle_rad)
    s = math.sin(angle_rad)
    if axis == "x":
        return ((1.0, 0.0, 0.0), (0.0, c, -s), (0.0, s, c))
    if axis == "y":
        return ((c, 0.0, s), (0.0, 1.0, 0.0), (-s, 0.0, c))
    if axis == "z":
        return ((c, -s, 0.0), (s, c, 0.0), (0.0, 0.0, 1.0))
    raise ValueError(f"unknown axis {axis!r}")


def axis_rotation(axis: Literal["x", "y", "z"], angle_deg: float) -> Matrix:
    """``Rot(axis, angle_deg)``: the rotation by ``angle_deg`` about the X, Y or Z axis."""
    return _axis_rotation(axis, _finite(angle_deg, "angle_deg"))


def multiply(a: Matrix, b: Matrix) -> Matrix:
    """The matrix product ``a b``."""
    return _multiply(_matrix(a, "a"), _matrix(b, "b"))


def transpose(m: Matrix) -> Matrix:
    """The transpose of ``m`` (the inverse of a rotation matrix)."""
    return _transpose(_matrix(m))


def rotate(m: Matrix, v: Sequence[float]) -> tuple[float, float, float]:
    """The product ``m v`` of a matrix and a three-component column vector."""
    mm = _matrix(m)
    x, y, z = _vector(v, 3, "the vector")
    return (
        mm[0][0] * x + mm[0][1] * y + mm[0][2] * z,
        mm[1][0] * x + mm[1][1] * y + mm[1][2] * z,
        mm[2][0] * x + mm[2][1] * y + mm[2][2] * z,
    )


# --------------------------------------------------------------------------------------------
# Angles
# --------------------------------------------------------------------------------------------


def euler_to_matrix(rx: float, ry: float, rz: float, convention: Convention) -> Matrix:
    """The rotation matrix of three angles in deg under ``convention`` (motion.md 14.1)."""
    name = _convention(convention)
    mx = _axis_rotation("x", _finite(rx, "rx"))
    my = _axis_rotation("y", _finite(ry, "ry"))
    mz = _axis_rotation("z", _finite(rz, "rz"))
    if name == "xyz_fixed":
        return _multiply(_multiply(mz, my), mx)
    return _multiply(_multiply(mx, my), mz)


def matrix_to_euler(m: Matrix, convention: Convention) -> tuple[float, float, float]:
    """The angles ``(rx, ry, rz)`` in deg of a rotation matrix, by the table of motion.md 14.1.

    ``ry`` is in [-90, 90] and ``rx``, ``rz`` in [-180, 180]. At gimbal lock
    (``abs(sin ry) > 1 - 1e-12``) the table's rule applies: ``rx = 0`` for ``xyz_fixed`` and
    ``rz = 0`` for ``zyx_fixed``, the other angle carrying the remaining rotation.
    """
    name = _convention(convention)
    r = _matrix(m)
    if name == "xyz_fixed":
        sin_ry = max(-1.0, min(1.0, -r[2][0]))
        ry_rad = math.asin(sin_ry)
        if abs(sin_ry) > _GIMBAL_SINE:
            rx_rad = 0.0
            rz_rad = math.atan2(-r[0][1], r[1][1])
        else:
            rx_rad = math.atan2(r[2][1], r[2][2])
            rz_rad = math.atan2(r[1][0], r[0][0])
    else:
        sin_ry = max(-1.0, min(1.0, r[0][2]))
        ry_rad = math.asin(sin_ry)
        if abs(sin_ry) > _GIMBAL_SINE:
            rz_rad = 0.0
            rx_rad = math.atan2(r[2][1], r[1][1])
        else:
            rx_rad = math.atan2(-r[1][2], r[2][2])
            rz_rad = math.atan2(-r[0][1], r[0][0])
    return (math.degrees(rx_rad), math.degrees(ry_rad), math.degrees(rz_rad))


# --------------------------------------------------------------------------------------------
# Quaternions, Log and Exp
# --------------------------------------------------------------------------------------------


def _quaternion_product(a: Quaternion, b: Quaternion) -> Quaternion:
    """Hamilton product ``a b`` (the rotation ``b`` followed by ``a``)."""
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    )


def _axis_quaternion(axis: int, angle_deg: float) -> Quaternion:
    half_rad = math.radians(angle_deg) / 2.0
    vector = [0.0, 0.0, 0.0]
    vector[axis] = math.sin(half_rad)
    return (math.cos(half_rad), vector[0], vector[1], vector[2])


def _canonical(q: Sequence[float]) -> Quaternion:
    """``q`` scaled to unit length with ``w >= 0``. ``q`` must be finite and non-zero."""
    scale = max(abs(component) for component in q)
    w, x, y, z = (component / scale for component in q)
    length = math.sqrt(w * w + x * x + y * y + z * z)
    if w < 0.0:
        length = -length
    return (w / length, x / length, y / length, z / length)


def _matrix_quaternion(r: Matrix) -> Quaternion:
    """The unit quaternion, ``w >= 0``, of a rotation matrix.

    The largest of the four components is found from the diagonal first and the others from it,
    which keeps full accuracy at every rotation angle, including near 180 deg.
    """
    (r00, r01, r02), (r10, r11, r12), (r20, r21, r22) = r
    trace = r00 + r11 + r22
    if trace > 0.0:
        w = 0.5 * math.sqrt(1.0 + trace)
        q = (w, (r21 - r12) / (4.0 * w), (r02 - r20) / (4.0 * w), (r10 - r01) / (4.0 * w))
    elif r00 >= r11 and r00 >= r22:
        x = 0.5 * math.sqrt(max(0.0, 1.0 + r00 - r11 - r22))
        q = ((r21 - r12) / (4.0 * x), x, (r01 + r10) / (4.0 * x), (r02 + r20) / (4.0 * x))
    elif r11 >= r22:
        y = 0.5 * math.sqrt(max(0.0, 1.0 - r00 + r11 - r22))
        q = ((r02 - r20) / (4.0 * y), (r01 + r10) / (4.0 * y), y, (r12 + r21) / (4.0 * y))
    else:
        z = 0.5 * math.sqrt(max(0.0, 1.0 - r00 - r11 + r22))
        q = ((r10 - r01) / (4.0 * z), (r02 + r20) / (4.0 * z), (r12 + r21) / (4.0 * z), z)
    if not all(math.isfinite(component) for component in q) or not any(q):
        raise ValueError("the matrix is not a rotation matrix")
    return _canonical(q)


def _quaternion_matrix(q: Quaternion) -> Matrix:
    """The rotation matrix of a unit quaternion."""
    w, x, y, z = q
    return (
        (1.0 - 2.0 * (y * y + z * z), 2.0 * (x * y - w * z), 2.0 * (x * z + w * y)),
        (2.0 * (x * y + w * z), 1.0 - 2.0 * (x * x + z * z), 2.0 * (y * z - w * x)),
        (2.0 * (x * z - w * y), 2.0 * (y * z + w * x), 1.0 - 2.0 * (x * x + y * y)),
    )


def _log(r: Matrix) -> tuple[Vector, float]:
    """``Log(r)`` as a unit axis and an angle in rad in [0, pi] (axis X for the identity)."""
    w, x, y, z = _matrix_quaternion(r)
    sine = math.sqrt(x * x + y * y + z * z)
    if sine == 0.0:
        return (1.0, 0.0, 0.0), 0.0
    return (x / sine, y / sine, z / sine), 2.0 * math.atan2(sine, w)


def _exp(axis: Vector, angle_rad: float) -> Matrix:
    """``Exp`` of the rotation vector ``angle_rad * axis`` (``axis`` of unit length)."""
    half_rad = angle_rad / 2.0
    s = math.sin(half_rad)
    return _quaternion_matrix((math.cos(half_rad), axis[0] * s, axis[1] * s, axis[2] * s))


def angle_between_deg(a: Matrix, b: Matrix) -> float:
    """The angle in deg (0 to 180) between two rotations: the length of ``Log(a^T b)``."""
    relative = _multiply(_transpose(_matrix(a, "a")), _matrix(b, "b"))
    return math.degrees(_log(relative)[1])


def interpolate(a: Matrix, b: Matrix, fraction: float) -> Matrix:
    """``a Exp(fraction Log(a^T b))``: the rotation ``fraction`` of the way from ``a`` to ``b``.

    The turn is about one fixed axis and the shorter way round; equal steps of ``fraction`` give
    equal angles. ``fraction`` must be in [0, 1]; 0 returns ``a`` and 1 returns ``b`` exactly.
    """
    ma = _matrix(a, "a")
    mb = _matrix(b, "b")
    f = _finite(fraction, "fraction")
    if not 0.0 <= f <= 1.0:
        raise ValueError(f"fraction must be in [0, 1], got {f!r}")
    if f == 0.0:
        return ma
    if f == 1.0:
        return mb
    axis, angle_rad = _log(_multiply(_transpose(ma), mb))
    return _multiply(ma, _exp(axis, f * angle_rad))


def euler_to_quaternion(
    rx: float, ry: float, rz: float, convention: Convention
) -> tuple[float, float, float, float]:
    """The unit quaternion ``(w, x, y, z)``, ``w >= 0``, of three angles in deg."""
    name = _convention(convention)
    qx = _axis_quaternion(0, _finite(rx, "rx"))
    qy = _axis_quaternion(1, _finite(ry, "ry"))
    qz = _axis_quaternion(2, _finite(rz, "rz"))
    if name == "xyz_fixed":
        product = _quaternion_product(_quaternion_product(qz, qy), qx)
    else:
        product = _quaternion_product(_quaternion_product(qx, qy), qz)
    return _canonical(product)


def quaternion_distance(a: Sequence[float], b: Sequence[float]) -> float:
    """The smaller of ``|a - b|`` and ``|a + b|`` after normalising both (``preflight.md`` C13).

    Raises ``ValueError`` if either is not four finite numbers or has zero length.
    """
    ua = _vector(a, 4, "a")
    ub = _vector(b, 4, "b")
    if not any(ua) or not any(ub):
        raise ValueError("a quaternion must have a non-zero length")
    na = _canonical(ua)
    nb = _canonical(ub)
    minus = math.sqrt(sum((p - q) ** 2 for p, q in zip(na, nb, strict=True)))
    plus = math.sqrt(sum((p + q) ** 2 for p, q in zip(na, nb, strict=True)))
    return min(minus, plus)
