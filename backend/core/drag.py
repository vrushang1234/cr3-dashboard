"""The rules of drag mode (gripper.md 11.1 and 11.3; M6 section 6).

``DragSupervisor`` keeps ``drag_ours``, whether the drag mode on the robot is this server's, and
decides each supervisor cycle whether a rule of gripper.md 11.3 ends it. It is pure: no clock and
no I/O. Time arrives in the facts (``now_ns`` is the caller's ``time.perf_counter_ns()``; the
attendance age arrives as ``unattended_s``). One owner, the core's state lock.

Rules of ``update``, in this order:

1. ``alarm``: ``ours`` false.
2. ``fresh`` and ``drag_status == 0`` after ``drag_status == 1`` had been seen on a fresh view
   since ``started``: ``ours`` false, ``ended`` true. Before that nothing ends (the start is still
   pending).
3. While ``ours``, drag mode has been seen on, and no ``drag_stop`` is pending, the first that
   applies: the speed rule (``latch`` ``drag_speed``); a joint at or beyond a soft limit on fresh
   feedback (``end`` ``limit``); ``unattended_s >= DRAG_UNATTENDED_S`` (``end`` ``unattended``);
   both links up and the session not enabled (``end`` ``session``).

The speed rule (rule 1 of gripper.md 11.3; motion.md 9.4): an evaluation takes two fresh views at
least ``DRAG_SPEED_SPAN_MS`` apart on the controller's clock, ``|xyz_now - xyz_ref| / dt``. It
counts when the speed is above ``DRAG_SPEED_LIMIT_FACTOR`` times the tool cap and the count
starts again when it is not; ``DRAG_SPEED_EVALUATIONS`` consecutive counted evaluations latch
Stop, and every further one while the speed stays above. A view closer than the span to the
reference is not evaluated and keeps the reference; a view whose timestamp does not advance past
the reference is skipped and becomes the reference. A view that is not fresh forgets the count.
When rule 3 does not apply the speed rule forgets its count and its reference.

``end`` asks the core to submit ``drag_stop`` with origin ``server`` and that reason; it is
returned on every cycle while its condition holds and no ``drag_stop`` is pending, so a
``drag_stop`` refused ``busy`` is submitted again on the next cycle (gripper.md 11.3).

None of these rules is a safety function. The physical E-stop is the safety device.
"""

import math
from dataclasses import dataclass
from typing import Final, Literal

__all__ = [
    "DRAG_END_REASONS",
    "DRAG_NOTICE_CODES",
    "DRAG_SPEED_EVALUATIONS",
    "DRAG_SPEED_LIMIT_FACTOR",
    "DRAG_SPEED_SPAN_MS",
    "DRAG_STOP_CAUSES",
    "DRAG_UNATTENDED_S",
    "DragDecision",
    "DragFacts",
    "DragSupervisor",
]

DRAG_SPEED_LIMIT_FACTOR: Final = 1.20
"""Drag mode is ended when the tool moves faster than this times the tool cap (gripper.md 2)."""

DRAG_SPEED_SPAN_MS: Final = 40
"""Least controller time between the two views of one speed evaluation (gripper.md 2)."""

DRAG_SPEED_EVALUATIONS: Final = 2
"""Consecutive evaluations above the limit that latch Stop with cause ``drag_speed``."""

DRAG_UNATTENDED_S: Final = 10.0
"""Drag mode is ended when the attendance clock has not been touched for this long."""

DRAG_STOP_CAUSES: Final = ("drag_speed", "drag_stop_failed")
"""The Stop causes drag mode adds; both latch at the planned-stop rung (gripper.md 11.4)."""

DRAG_END_REASONS: Final = ("limit", "unattended", "session", "shutdown")
"""The ``reason`` of a ``drag_stop`` with origin ``server`` or ``shutdown``."""

DRAG_NOTICE_CODES: Final = ("drag_ended_limit", "drag_ended_unattended", "drag_ended_session")
"""The notices of drag rules 2 to 4 (gripper.md 11.3)."""

_MS_PER_S: Final = 1000.0

type _EndReason = Literal["limit", "unattended", "session"]


@dataclass(frozen=True, slots=True)
class DragFacts:
    """What the core knows at one supervisor cycle."""

    now_ns: int
    fresh: bool  # the newest view is fresh and the feedback link is up
    drag_status: int  # of the newest view, fresh or not
    alarm: bool  # error_status == 1 or robot_mode == 9 on the newest view
    links_up: bool  # the dashboard and the feedback link are up
    session_enabled: bool
    drag_stop_pending: bool  # a drag_stop operation is pending
    tool_xyz_mm: tuple[float, float, float]
    timestamp_ms: int  # the controller's, of the newest view
    limit_joint: int | None  # 1 to 6: the lowest joint at or beyond a soft limit; None: none
    unattended_s: float  # since the last attendance touch
    tool_speed_cap_mm_s: float


@dataclass(frozen=True, slots=True)
class DragDecision:
    """What the core carries out after one ``update``."""

    ours: bool  # drag_ours after this update
    ended: bool  # drag mode of ours ended on this update
    end: _EndReason | None  # submit drag_stop with origin server
    latch: Literal["drag_speed"] | None
    joint: int | None  # with "limit"
    speed_mm_s: float | None  # with "drag_speed"


class DragSupervisor:
    """``drag_ours`` and the rules that end drag mode of ours. Not thread-safe: one owner."""

    def __init__(self) -> None:
        self._ours: bool = False
        self._seen_on: bool = False  # drag_status == 1 seen on a fresh view since started
        self._reference: tuple[tuple[float, float, float], int] | None = None
        self._over_count: int = 0

    @property
    def ours(self) -> bool:
        """``drag_ours``: drag mode on the robot was started by this server and has not ended."""
        return self._ours

    def started(self) -> None:
        """A ``drag_start`` was accepted: drag mode is ours from now on."""
        self._ours = True
        self._seen_on = False
        self._forget_speed()

    def start_failed(self, drag_status: int | None) -> None:
        """The ``drag_start`` operation failed; ``drag_status`` is the newest view's, if any.

        ``ours`` stays true only if ``drag_status == 1``: the command took effect and only its
        reply was lost (gripper.md 11.1); drag mode then counts as seen on, so the rules of
        ``update`` can end it.
        """
        if self._ours and drag_status == 1:
            self._seen_on = True
            return
        self._ours = False
        self._seen_on = False
        self._forget_speed()

    def update(self, facts: DragFacts) -> DragDecision:
        """One supervisor cycle: the rules in the order of the module docstring."""
        if not self._ours:
            return _decision(ours=False)
        # Rule 1
        if facts.alarm:
            self._end_ours()
            return _decision(ours=False)
        # Rule 2
        if facts.fresh and facts.drag_status == 1:
            self._seen_on = True
        if not self._seen_on:
            self._forget_speed()
            return _decision(ours=True)
        if facts.fresh and facts.drag_status == 0:
            self._end_ours()
            return _decision(ours=False, ended=True)
        # Rule 3
        if facts.drag_stop_pending:
            self._forget_speed()
            return _decision(ours=True)
        speed_mm_s = self._speed_rule(facts)
        if speed_mm_s is not None:
            return _decision(ours=True, latch="drag_speed", speed_mm_s=speed_mm_s)
        if facts.fresh and facts.limit_joint is not None:
            return _decision(ours=True, end="limit", joint=facts.limit_joint)
        if facts.unattended_s >= DRAG_UNATTENDED_S:
            return _decision(ours=True, end="unattended")
        if facts.links_up and not facts.session_enabled:
            return _decision(ours=True, end="session")
        return _decision(ours=True)

    # -- helpers -----------------------------------------------------------------------------

    def _speed_rule(self, facts: DragFacts) -> float | None:
        """The measured speed (mm/s) when the speed rule latches on this view, else ``None``."""
        if not facts.fresh:
            self._over_count = 0
            return None
        xyz = facts.tool_xyz_mm
        timestamp_ms = facts.timestamp_ms
        reference = self._reference
        if reference is None:
            self._reference = (xyz, timestamp_ms)
            return None
        reference_xyz, reference_ms = reference
        dt_ms = timestamp_ms - reference_ms
        if dt_ms <= 0:
            # The controller's clock did not advance: skipped, neither counts nor resets.
            self._reference = (xyz, timestamp_ms)
            return None
        if dt_ms < DRAG_SPEED_SPAN_MS:
            return None  # too close to the reference: no evaluation
        self._reference = (xyz, timestamp_ms)
        speed_mm_s = math.dist(xyz, reference_xyz) / (dt_ms / _MS_PER_S)
        if not math.isfinite(speed_mm_s):
            speed_mm_s = math.inf  # unusable data counts as over the limit
        if speed_mm_s > DRAG_SPEED_LIMIT_FACTOR * facts.tool_speed_cap_mm_s:
            self._over_count += 1
        else:
            self._over_count = 0
        if self._over_count >= DRAG_SPEED_EVALUATIONS:
            return speed_mm_s
        return None

    def _forget_speed(self) -> None:
        self._reference = None
        self._over_count = 0

    def _end_ours(self) -> None:
        self._ours = False
        self._seen_on = False
        self._forget_speed()


def _decision(
    *,
    ours: bool,
    ended: bool = False,
    end: _EndReason | None = None,
    latch: Literal["drag_speed"] | None = None,
    joint: int | None = None,
    speed_mm_s: float | None = None,
) -> DragDecision:
    return DragDecision(
        ours=ours, ended=ended, end=end, latch=latch, joint=joint, speed_mm_s=speed_mm_s
    )
