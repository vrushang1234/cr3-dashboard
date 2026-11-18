"""Motion ownership in the session layer (``session.md`` 6, M5 task file section 5.1).

A held control or a running step exists only as a **motion** owned by one client's control
connection; at most one motion exists per robot, and a motion id is not accepted twice. The
registry only records who owns what. The watchdog is not here: it lives in the motion thread,
which is handed each message's **effective time** (``effective_ns``).

Pure event-loop objects: no clock is read here and nothing is locked. Used from the web layer's
event loop only. Standard library only. Nothing here grows without bound.

The checks of a ``motion_start`` (as amended by the orchestrator's ruling), the first failure
answering ``refused``: a malformed message (``bad_message``) · ``not_lock_holder`` ·
``not_synced`` · ``late`` (``age_ms`` above ``MOTION_START_MAX_AGE_MS``), all made by the web
layer · then ``MotionRegistry.begin``: a reused id (``bad_message``), then ``motion_active`` ·
for a plan, the token (``plan_void``) · admission by the core. A motion that ``begin``
registered and that a later check refuses is removed again with ``finish``.

A reused id is one among the ids of the most recent ``RECENT_MOTION_IDS`` well-formed starts
(accepted or refused, on any robot), or the id of a motion that is active now. A duplicate older
than that is refused as ``late`` long before, since a start older than 150 ms is late.

Wherever a rule can err it errs towards stopping: a malformed argument is refused, a remembered
id is refused even if its first start was refused, an active motion's id is never forgotten,
``finish`` never removes a motion it does not name, and an effective time is rounded towards the
past.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction
from typing import Final

__all__ = [
    "MOTION_START_MAX_AGE_MS",
    "RECENT_MOTION_IDS",
    "MotionRegistry",
    "effective_ns",
]

MOTION_START_MAX_AGE_MS: Final = 150.0
RECENT_MOTION_IDS: Final = 4096  # the ids of this many recent starts are remembered

_NS_PER_MS: Final = 1_000_000


def effective_ns(t_rx_ns: int, age_ms: float) -> int:
    """The server-clock time, in ``time.perf_counter_ns()`` nanoseconds, at which the tab sent a
    message: ``t_rx_ns - age_ms``.

    ``t_rx_ns`` is the message's receive time and ``age_ms`` the age the web layer computed for
    it (``session.md`` 4). The age is rounded up to a whole nanosecond, so the effective time is
    never later than the exact difference: a rounding never extends a motion.

    Raises ``ValueError`` for an ``age_ms`` that is not a finite number of at least zero (an age
    can never make a message younger than its receipt), and ``TypeError`` for a ``t_rx_ns`` that
    is not an ``int``.
    """
    if isinstance(t_rx_ns, bool) or not isinstance(t_rx_ns, int):
        raise TypeError("t_rx_ns must be an int of nanoseconds")
    if (
        isinstance(age_ms, bool)
        or not isinstance(age_ms, int | float)
        or not math.isfinite(age_ms)
        or age_ms < 0.0
    ):
        raise ValueError("age_ms must be a finite number of milliseconds, at least zero")
    # Exact arithmetic: the float product can round down by a fraction of a nanosecond, which
    # would make the result one nanosecond later than the true value.
    return t_rx_ns - math.ceil(Fraction(age_ms) * _NS_PER_MS)


@dataclass(frozen=True, slots=True)
class _Motion:
    motion_id: str
    owner_client_id: str
    hold: bool


def _is_name(value: object) -> bool:
    return isinstance(value, str) and value != ""


class MotionRegistry:
    """The active motion of each robot and the ids of the most recent starts.

    The registry holds a motion from ``begin`` until ``finish`` names it; it never holds one
    that was finished. It remembers the ids of the last ``RECENT_MOTION_IDS`` well-formed starts,
    oldest forgotten first, plus each active motion's id for as long as it is active. Server
    start: no motions, no ids remembered.
    """

    def __init__(self) -> None:
        self._active: dict[str, _Motion] = {}  # robot id -> its one motion
        # Ids of the most recent well-formed starts, oldest first; at most RECENT_MOTION_IDS.
        self._recent: dict[str, None] = {}

    def begin(self, robot_id: str, motion_id: str, client_id: str, *, hold: bool) -> str | None:
        """Register a motion owned by ``client_id`` on ``robot_id``.

        ``None``: registered. ``"bad_message"``: an argument is malformed (an id that is not a
        non-empty string, or ``hold`` that is not a ``bool``), or ``motion_id`` is reused: it is
        among the ids of the last ``RECENT_MOTION_IDS`` well-formed starts on any robot, accepted
        or refused, or it is an active motion's id. ``"motion_active"``: the robot already has a
        motion. The reused id is checked first. A refused start registers nothing; a well-formed
        start's id becomes the most recent one remembered either way.
        """
        if not (_is_name(robot_id) and _is_name(motion_id) and _is_name(client_id)):
            return "bad_message"
        if not isinstance(hold, bool):
            return "bad_message"
        reused = motion_id in self._recent or any(
            motion.motion_id == motion_id for motion in self._active.values()
        )
        self._remember(motion_id)
        if reused:
            return "bad_message"
        if robot_id in self._active:
            return "motion_active"
        self._active[robot_id] = _Motion(motion_id, client_id, hold)
        return None

    def active(self, robot_id: str) -> tuple[str, str, bool] | None:
        """The robot's motion as ``(motion id, owner client id, hold)``, or ``None``.

        The owner's id is a secret (ruling 5): it is for comparison inside the server only."""
        motion = self._active.get(robot_id)
        if motion is None:
            return None
        return (motion.motion_id, motion.owner_client_id, motion.hold)

    def owned_by(self, client_id: str) -> tuple[tuple[str, str], ...]:
        """Every ``(robot id, motion id)`` whose motion ``client_id`` owns, ordered by robot
        id."""
        return tuple(
            (robot_id, motion.motion_id)
            for robot_id, motion in sorted(self._active.items())
            if motion.owner_client_id == client_id
        )

    def finish(self, robot_id: str, motion_id: str) -> None:
        """Forget the robot's motion if it is ``motion_id``. Anything else (no motion, another
        motion, an unknown robot) changes nothing. The id stays remembered while it is among
        the recent starts. Idempotent."""
        motion = self._active.get(robot_id)
        if motion is not None and motion.motion_id == motion_id:
            del self._active[robot_id]

    def _remember(self, motion_id: str) -> None:
        """Make ``motion_id`` the most recent remembered id, forgetting the oldest beyond
        ``RECENT_MOTION_IDS``. An active motion's id is refused by ``begin`` even once it has
        been forgotten here."""
        self._recent.pop(motion_id, None)
        self._recent[motion_id] = None
        while len(self._recent) > RECENT_MOTION_IDS:
            del self._recent[next(iter(self._recent))]
