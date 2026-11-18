"""The orientation-convention verifier (motion.md 15; PLAN.md item 46).

The feedback reports the tool's orientation twice: as three angles (``tool_vector_actual``) and
as a quaternion (``actual_quaternion``). Which of the two conventions of ``preflight.md`` C13 turns
the angles into the controller's rotation is not documented, and straight-line moves that change
the tool's orientation need it. ``ConventionVerifier`` decides it from the feedback, view by view,
and decides nothing else.

For a view whose quaternion is usable (finite, not all zeros, length within 0.001 of 1, and
finite angles), the quaternion of the angles under each convention is compared with the reported
one as C13 does (``CONVENTION_MATCH``). The view's **bucket** is its three angles each divided by
``CONVENTION_BUCKET_DEG`` and rounded.

- Exactly one convention matches: it gains the bucket among its discriminating poses, and the
  other convention is excluded for the rest of the run.
- Both match: nothing.
- Neither matches: a contradiction for both (it counts against a verified convention).

Status: ``unavailable`` until a usable view has been seen; ``verified`` once one convention has
``CONVENTION_MIN_POSES`` discriminating poses and has never been excluded; ``contradicted`` when
both are excluded or, after ``verified``, ``CONVENTION_FAIL_COUNT`` consecutive evaluations did not
match the verified convention (final for the run); ``unverified`` otherwise. A view whose
quaternion is not usable is not an evaluation: it changes nothing.

Thread-safe: one supervisor thread calls ``update`` while the planning thread reads the status.
"""

import math
import threading
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Final, Literal, get_args

from backend.control.rotation import Convention, euler_to_quaternion, quaternion_distance

__all__ = [
    "CONVENTION_BUCKET_DEG",
    "CONVENTION_FAIL_COUNT",
    "CONVENTION_MATCH",
    "CONVENTION_MIN_POSES",
    "QUATERNION_LENGTH_TOL",
    "ConventionVerifier",
    "VerifierStatus",
]

CONVENTION_MATCH: Final = 0.001
"""Quaternion distance that counts as a match (motion.md 2; ``preflight.md`` C13)."""
CONVENTION_BUCKET_DEG: Final = 5.0
"""Poses in different buckets of this size, deg, count as different."""
CONVENTION_MIN_POSES: Final = 3
"""Discriminating poses needed for ``verified``."""
CONVENTION_FAIL_COUNT: Final = 3
"""Consecutive evaluations not matching the verified convention that withdraw it."""
QUATERNION_LENGTH_TOL: Final = 0.001
"""A reported quaternion is usable only when its length is within this of 1 (motion.md 15)."""

type VerifierStatus = Literal["unavailable", "unverified", "verified", "contradicted"]

_CONVENTIONS: Final[tuple[Convention, ...]] = get_args(Convention)


def _usable(
    angles_deg: Sequence[float], quaternion_wxyz: Sequence[float]
) -> tuple[tuple[float, float, float], tuple[float, float, float, float]] | None:
    """The view's angles and quaternion as floats, or ``None`` when it cannot be evaluated."""
    try:
        angles = tuple(float(value) for value in angles_deg)
        quaternion = tuple(float(value) for value in quaternion_wxyz)
    except TypeError, ValueError:
        return None
    if len(angles) != 3 or len(quaternion) != 4:
        return None
    if not all(math.isfinite(value) for value in (*angles, *quaternion)):
        return None
    if not any(quaternion):
        return None
    length = math.sqrt(math.fsum(component * component for component in quaternion))
    if not abs(length - 1.0) <= QUATERNION_LENGTH_TOL:
        return None
    rx, ry, rz = angles
    w, x, y, z = quaternion
    return (rx, ry, rz), (w, x, y, z)


class ConventionVerifier:
    """Verifies the controller's angle convention from feedback views (motion.md 15).

    One per robot for the whole server run; nothing about it is stored.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen_usable = False
        self._buckets: dict[str, set[tuple[int, int, int]]] = {name: set() for name in _CONVENTIONS}
        self._excluded: dict[str, bool] = dict.fromkeys(_CONVENTIONS, False)
        self._verified: Convention | None = None
        self._misses = 0  # consecutive evaluations not matching the verified convention
        self._contradicted = False

    def update(self, angles_deg: Sequence[float], quaternion_wxyz: Sequence[float]) -> None:
        """Evaluate one view: the tool's ``(rx, ry, rz)`` in deg and the reported ``(w, x, y, z)``.

        A view whose quaternion is all zeros, not of unit length within 0.001, or holds anything
        that is not a finite number is not evaluated. Never raises for a bad view.
        """
        view = _usable(angles_deg, quaternion_wxyz)
        if view is None:
            return
        angles, reported = view
        matches: dict[str, bool] = {}
        for name in _CONVENTIONS:
            try:
                expected = euler_to_quaternion(*angles, name)
                matches[name] = quaternion_distance(expected, reported) <= CONVENTION_MATCH
            except ValueError:
                matches[name] = False
        bucket = (
            round(angles[0] / CONVENTION_BUCKET_DEG),
            round(angles[1] / CONVENTION_BUCKET_DEG),
            round(angles[2] / CONVENTION_BUCKET_DEG),
        )
        with self._lock:
            self._seen_usable = True
            if self._contradicted:
                return
            matching = [name for name in _CONVENTIONS if matches[name]]
            if len(matching) == 1:
                only = matching[0]
                self._buckets[only].add(bucket)
                for name in _CONVENTIONS:
                    if name != only:
                        self._excluded[name] = True
            if self._verified is not None:
                if matches[self._verified] and not self._excluded[self._verified]:
                    self._misses = 0
                else:
                    self._misses += 1
                if self._excluded[self._verified] or self._misses >= CONVENTION_FAIL_COUNT:
                    self._contradicted = True
                    self._verified = None
                    return
            if all(self._excluded.values()):
                self._contradicted = True
                self._verified = None
                return
            if self._verified is None:
                for name in _CONVENTIONS:
                    if (
                        not self._excluded[name]
                        and len(self._buckets[name]) >= CONVENTION_MIN_POSES
                    ):
                        self._verified = name
                        self._misses = 0
                        break

    @property
    def status(self) -> VerifierStatus:
        """``unavailable``, ``unverified``, ``verified`` or ``contradicted`` (motion.md 15)."""
        with self._lock:
            if self._contradicted:
                return "contradicted"
            if self._verified is not None:
                return "verified"
            if not self._seen_usable:
                return "unavailable"
            return "unverified"

    @property
    def convention(self) -> Convention | None:
        """The verified convention; ``None`` unless the status is ``verified``."""
        with self._lock:
            if self._contradicted:
                return None
            return self._verified

    @property
    def discriminating_poses(self) -> Mapping[str, int]:
        """How many buckets each convention alone has matched, by convention name."""
        with self._lock:
            return MappingProxyType({name: len(self._buckets[name]) for name in _CONVENTIONS})
