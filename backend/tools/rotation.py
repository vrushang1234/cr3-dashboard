"""Rotation helpers for the preflight's orientation check (preflight.md C13). Standard library only.

Angles are in degrees; quaternions are ``(w, x, y, z)``.
"""

import math
from collections.abc import Sequence
from typing import Literal

__all__ = [
    "euler_to_quaternion",
    "quaternion_error",
    "rotation_angle_between_deg",
    "wrapped_difference_deg",
]

Quaternion = tuple[float, float, float, float]


def _multiply(a: Quaternion, b: Quaternion) -> Quaternion:
    """Hamilton product ``a * b`` (the rotation ``b`` followed by ``a``)."""
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    )


def _axis(angle_deg: float, axis: int) -> Quaternion:
    """The unit quaternion of a rotation by ``angle_deg`` about the X (0), Y (1) or Z (2) axis."""
    half_rad = math.radians(angle_deg) / 2.0
    vector = [0.0, 0.0, 0.0]
    vector[axis] = math.sin(half_rad)
    return (math.cos(half_rad), vector[0], vector[1], vector[2])


def _canonical(q: Quaternion) -> Quaternion:
    """Normalise to unit length with ``w >= 0``."""
    length = math.sqrt(sum(component * component for component in q))
    w, x, y, z = (component / length for component in q)
    if w < 0.0:
        return (-w, -x, -y, -z)
    return (w, x, y, z)


def euler_to_quaternion(
    rx_deg: float,
    ry_deg: float,
    rz_deg: float,
    convention: Literal["xyz_fixed", "zyx_fixed"],
) -> tuple[float, float, float, float]:
    """The unit quaternion ``(w, x, y, z)``, ``w >= 0``, of three angles in deg.

    ``xyz_fixed``: ``R = Rz(rz) * Ry(ry) * Rx(rx)``; ``zyx_fixed``: ``R = Rx(rx) * Ry(ry) * Rz(rz)``
    (the matrices of preflight.md C13).
    """
    qx = _axis(rx_deg, 0)
    qy = _axis(ry_deg, 1)
    qz = _axis(rz_deg, 2)
    if convention == "xyz_fixed":
        product = _multiply(_multiply(qz, qy), qx)
    elif convention == "zyx_fixed":
        product = _multiply(_multiply(qx, qy), qz)
    else:
        raise ValueError(f"unknown convention {convention!r}")
    return _canonical(product)


def _unit(q: Sequence[float]) -> Quaternion:
    """Validate four finite numbers of non-zero length and normalise them."""
    if isinstance(q, (str, bytes)):
        raise ValueError("a quaternion must be four numbers")
    try:
        values = [float(component) for component in q]
    except (TypeError, ValueError) as exc:
        raise ValueError("a quaternion must be four numbers") from exc
    if len(values) != 4 or not all(math.isfinite(component) for component in values):
        raise ValueError("a quaternion must be four finite numbers")
    scale = max(abs(component) for component in values)
    if scale == 0.0:
        raise ValueError("a quaternion must have a non-zero length")
    scaled = [component / scale for component in values]
    length = math.sqrt(sum(component * component for component in scaled))
    return (scaled[0] / length, scaled[1] / length, scaled[2] / length, scaled[3] / length)


def quaternion_error(a: Sequence[float], b: Sequence[float]) -> float:
    """The smaller of ``|a - b|`` and ``|a + b|`` after normalising both quaternions.

    Raises ``ValueError`` if either is not four finite numbers or has zero length.
    """
    ua = _unit(a)
    ub = _unit(b)
    minus = math.sqrt(sum((p - q) ** 2 for p, q in zip(ua, ub, strict=True)))
    plus = math.sqrt(sum((p + q) ** 2 for p, q in zip(ua, ub, strict=True)))
    return min(minus, plus)


def wrapped_difference_deg(a: float, b: float) -> float:
    """``a - b`` in deg wrapped into the interval (-180, 180]."""
    difference = ((a - b + 180.0) % 360.0) - 180.0
    if difference <= -180.0:
        difference += 360.0
    if difference > 180.0:
        difference -= 360.0
    return difference


def rotation_angle_between_deg(a_deg: Sequence[float], b_deg: Sequence[float]) -> float:
    """Angle in deg (0 to 180) of the relative rotation between two ``(rx, ry, rz)`` triples.

    Both triples are read as ``xyz_fixed`` angles, so two descriptions of one rotation (for
    example near ``ry = +/-90 deg``) give 0.
    """
    qa = euler_to_quaternion(a_deg[0], a_deg[1], a_deg[2], "xyz_fixed")
    qb = euler_to_quaternion(b_deg[0], b_deg[1], b_deg[2], "xyz_fixed")
    # conj(qa) * qb: the scalar part is the dot product, the vector part the rest.
    relative = _multiply((qa[0], -qa[1], -qa[2], -qa[3]), qb)
    vector = math.sqrt(relative[1] ** 2 + relative[2] ** 2 + relative[3] ** 2)
    return math.degrees(2.0 * math.atan2(vector, abs(relative[0])))
