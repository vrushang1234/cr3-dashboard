"""Latched detection of external control (core.md 6.2, M4 section 5).

While this session has the arm enabled, the server expects the robot to change only as its own
commands cause. ``ExternalDetector`` watches for the four observations of core.md 6.2 and reports
one of them once it has held, with no alarm, for ``EXTERNAL_CONFIRM_MS``; an emergency stop must
read as an alarm, not as a change made elsewhere. The detector is pure: the core feeds it facts
every supervisor cycle and carries out the latch it reports. It reads no clock.

| Observation (core.md 6.2)                                     | Reason                  |
|---------------------------------------------------------------|-------------------------|
| ``enable_status`` 1 to 0, or mode 5/7 to 4 or 3               | disabled_elsewhere      |
| ``speed_scaling`` differs from the value recorded at enable   | speed_ratio_changed     |
| ``drag_status`` 0 to 1 that this server did not start         | drag_started_during_session |
| mode 7 and measured motion, outside the windows of ruling 59  | moved_during_session        |
| mode 2, 8 or 11 (brake open, recording, jog)                  | mode_<name>_during_session  |

The last row is ruling 7 of BOARD.md (rulings after the Phase 1 and 2 review): a mode this server
cannot cause, seen during the session, latches like the others, so ``session_enabled`` cannot
survive it. Its reasons are ``mode_brake_open_during_session``, ``mode_recording_during_session``
and ``mode_jog_during_session``, after the mode seen when it latches.

Ruling 59: the arm's own motion is never external control. Mode 7 is attributed to this server
(a) while a stream of ours is active, (b) after one ended, until the arm is at rest and the mode
no longer says running, or the calibrated ``SETTLE_TIMEOUT_S`` has passed (ruling 68 a; the core
judges both and reports ``in_settle_time``), and (c) while a Stop sequence is in progress
(latched, not yet at rest).

Ruling 68 (c): the mode alone never latches "moved". The row needs measured motion too: the arm
is not at rest by the rule of ruling 4 (``at_rest`` false). A controller that keeps reporting
running after the arm has stopped by measurement, or external motion slower than the rest
thresholds, is shown only as the derived, unlatched state of core.md 7.2 D16. The other rows do
not read ``at_rest``.

Drag mode of ours (M6, gripper.md 11.2) is the arm moved by the operator's hand, never external
control: while ``drag_ours`` is true the rows ``disabled_elsewhere``, ``speed_ratio_changed`` and
``moved_during_session`` neither start nor hold. Ruling 7's mode row is unchanged. BOARD.md
ruling 118(a): while ``drag_ours`` is true the previous enable status and mode that the first row
compares against are not updated; they keep the values from when the suspension began, so a
disable from elsewhere during drag mode of ours is seen as a transition on the first evaluation
after it, and a value that read differently only while drag mode was on latches nothing. The
second row compares against ``recorded_speed_scaling``, which the detector never updates.

A pending ``disable`` operation explains the first row, a pending ``enable`` the second. Nothing is
reported while ``session_enabled`` is false or an alarm is present (``error_status == 1`` or mode
9), and an observation in progress is then forgotten.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from backend.core.operations import OperationKind

__all__ = [
    "DISABLED_ELSEWHERE",
    "DRAG_STARTED_ELSEWHERE",
    "EXTERNAL_CONFIRM_MS",
    "EXTERNAL_MODE_REASONS",
    "MOVED_ELSEWHERE",
    "SPEED_RATIO_CHANGED",
    "ExternalDetector",
    "ExternalFacts",
    "PreviousFacts",
]

EXTERNAL_CONFIRM_MS: Final[int] = 100
"""An observation latches only if it still holds, with no alarm, this long after it was first
seen (M4 section 2)."""

DISABLED_ELSEWHERE: Final = "disabled_elsewhere"
SPEED_RATIO_CHANGED: Final = "speed_ratio_changed"
DRAG_STARTED_ELSEWHERE: Final = "drag_started_during_session"
MOVED_ELSEWHERE: Final = "moved_during_session"
EXTERNAL_MODE_REASONS: Final[Mapping[int, str]] = MappingProxyType(
    {
        2: "mode_brake_open_during_session",
        8: "mode_recording_during_session",
        11: "mode_jog_during_session",
    }
)
_EXTERNAL_MODE: Final = "external_mode"  # the row's key; reported as EXTERNAL_MODE_REASONS[mode]

# The rows that drag mode of ours suspends (M6 section 6; gripper.md 11.2).
_SUSPENDED_IN_DRAG: Final[frozenset[str]] = frozenset(
    {DISABLED_ELSEWHERE, SPEED_RATIO_CHANGED, MOVED_ELSEWHERE}
)

# Row order of core.md 6.2, then ruling 7's row; when several observations mature on one call the
# first is reported.
_ROW_ORDER: Final = (
    DISABLED_ELSEWHERE,
    SPEED_RATIO_CHANGED,
    DRAG_STARTED_ELSEWHERE,
    MOVED_ELSEWHERE,
    _EXTERNAL_MODE,
)

_NS_PER_MS: Final[int] = 1_000_000
_ENABLED_MODES: Final[frozenset[int]] = frozenset({5, 7})
_DISABLED_MODES: Final[frozenset[int]] = frozenset({3, 4})
_MODE_RUNNING: Final[int] = 7
_MODE_ERROR: Final[int] = 9


@dataclass(frozen=True, slots=True)
class ExternalFacts:
    """What the core knows at one supervisor cycle. ``now_ns`` is ``time.perf_counter_ns()``."""

    now_ns: int
    session_enabled: bool
    robot_mode: int
    enable_status: int
    error_status: int
    drag_status: int
    speed_scaling: float
    recorded_speed_scaling: float | None  # recorded when the enable operation finished
    drag_ours: bool
    stream_active: bool  # ruling 59 (a): a stream of ours is active
    in_settle_time: bool  # ruling 59 (b): a stream of ours ended and the arm has not settled yet
    explaining_operation: OperationKind | None  # the pending operation, if any
    stop_in_progress: bool = False  # ruling 59 (c): Stop is latched and not yet at rest
    # Ruling 68 (c): the arm is at rest by measurement (ruling 4) on fresh feedback. False when
    # it is moving or not known to be still, so a caller that does not say counts as moving.
    at_rest: bool = False


@dataclass(frozen=True, slots=True)
class PreviousFacts:
    robot_mode: int
    enable_status: int
    drag_status: int


class ExternalDetector:
    """Reports a latched external-control reason once. Not thread-safe: one owner."""

    def __init__(self) -> None:
        self._previous: PreviousFacts | None = None
        self._first_seen_ns: dict[str, int] = {}
        self._reported: bool = False

    def update(self, facts: ExternalFacts) -> str | None:
        """One supervisor cycle. Returns a reason of core.md 6.2 once, when it latches, else None.

        After a report it returns ``None`` until ``reset``.
        """
        previous = self._previous
        if facts.drag_ours and previous is not None:
            # Ruling 118(a): the first row's comparison values stay as they were.
            self._previous = PreviousFacts(
                previous.robot_mode, previous.enable_status, facts.drag_status
            )
        else:
            self._previous = PreviousFacts(facts.robot_mode, facts.enable_status, facts.drag_status)
        if self._reported:
            return None
        alarm = facts.error_status == 1 or facts.robot_mode == _MODE_ERROR
        if not facts.session_enabled or alarm:
            self._first_seen_ns.clear()
            return None

        for reason in _ROW_ORDER:
            seen, holds, explained = _observe(reason, facts, previous)
            if explained or not holds:
                self._first_seen_ns.pop(reason, None)
            elif seen and reason not in self._first_seen_ns:
                self._first_seen_ns[reason] = facts.now_ns

        confirm_ns = EXTERNAL_CONFIRM_MS * _NS_PER_MS
        for reason in _ROW_ORDER:
            first_ns = self._first_seen_ns.get(reason)
            if first_ns is not None and facts.now_ns - first_ns >= confirm_ns:
                self._reported = True
                self._first_seen_ns.clear()
                if reason == _EXTERNAL_MODE:
                    return EXTERNAL_MODE_REASONS[facts.robot_mode]
                return reason
        return None

    def reset(self) -> None:
        """Forget everything: at session reset and at acknowledge."""
        self._previous = None
        self._first_seen_ns.clear()
        self._reported = False


def _observe(
    reason: str, facts: ExternalFacts, previous: PreviousFacts | None
) -> tuple[bool, bool, bool]:
    """``(seen now, still holds, explained)`` for one row of core.md 6.2.

    ``seen`` starts an observation; ``holds`` keeps one that has started.
    """
    if facts.drag_ours and reason in _SUSPENDED_IN_DRAG:
        return False, False, False
    if reason == DISABLED_ELSEWHERE:
        holds = facts.enable_status == 0 or facts.robot_mode in _DISABLED_MODES
        seen = previous is not None and (
            (previous.enable_status == 1 and facts.enable_status == 0)
            or (previous.robot_mode in _ENABLED_MODES and facts.robot_mode in _DISABLED_MODES)
        )
        return seen, holds, facts.explaining_operation is OperationKind.DISABLE
    if reason == SPEED_RATIO_CHANGED:
        recorded = facts.recorded_speed_scaling
        holds = recorded is not None and facts.speed_scaling != recorded
        return holds, holds, facts.explaining_operation is OperationKind.ENABLE
    if reason == DRAG_STARTED_ELSEWHERE:
        holds = facts.drag_status == 1 and not facts.drag_ours
        seen = holds and previous is not None and previous.drag_status == 0
        return seen, holds, False
    if reason == _EXTERNAL_MODE:
        holds = facts.robot_mode in EXTERNAL_MODE_REASONS
        return holds, holds, False
    # MOVED_ELSEWHERE: motion is ours, not someone else's, in the three windows of ruling 59;
    # outside them it needs measured motion as well as the mode (ruling 68 c).
    holds = (
        facts.robot_mode == _MODE_RUNNING
        and facts.at_rest is not True
        and not facts.stream_active
        and not facts.in_settle_time
        and not facts.stop_in_progress
    )
    return holds, holds, False
