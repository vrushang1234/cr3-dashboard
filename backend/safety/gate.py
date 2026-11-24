"""The readiness gate (motion.md 7).

Evaluated on every tick with a stream active and at admission. The rows are judged R1 to R8,
then R10, then R9: the verdict is the first failing hard row, else the soft row. Freshness (R9)
is the only soft row and is judged last, so a stale view that also fails a hard row (``drag``
included) is a hard failure and no ``ServoJ`` is sent on that tick (I12; BOARD.md ruling 202(a)):

| #  | Condition                                                 | Failure          | Class      |
|----|-----------------------------------------------------------|------------------|------------|
| R1 | feedback and dashboard links up; no reset; session enabled | `session`        | hard       |
| R2 | the packet's robot type is the model's                    | `wrong_robot`    | hard       |
| R3 | `enable_status == 1`                                      | `not_enabled`    | hard       |
| R4 | `error_status == 0` and `robot_mode != 9`                 | `alarm`          | hard       |
| R5 | `robot_mode` is 5 or 7                                    | `mode`           | hard       |
| R6 | `run_queued_cmd == 1`                                     | `queue_stopped`  | hard       |
| R7 | the motion link is up                                     | `motion_link`    | hard       |
| R8 | the Stop latch is not set                                 | `latched`        | start only |
| R9 | the view is fresh (core.md 4.3: F1, F2, F3)               | `stale_feedback` | soft       |
| R10| `drag_status == 0` (Phase 4)                              | `drag`           | hard       |

A pure function; standard library only; no clock reads. A flag counts as true only when it is
exactly ``True``; a status counts as good only when it equals the value named. R8 is checked
only when ``starting``, and its failure is reported as hard (it never allows a stream to run).
R10 is independent of R5: the drag flag is read itself, whatever the mode says (gripper.md 11).
"""

from dataclasses import dataclass
from typing import Final

__all__ = [
    "GATE_FAILURES",
    "HARD_FAILURES",
    "GateInputs",
    "GateVerdict",
    "check_gate",
]

GATE_FAILURES: Final = (
    "session",
    "wrong_robot",
    "not_enabled",
    "alarm",
    "mode",
    "queue_stopped",
    "motion_link",
    "latched",
    "stale_feedback",
    "drag",
)
"""The failure names of rows R1 to R10, in row order."""

HARD_FAILURES: Final = frozenset((*GATE_FAILURES[:7], "drag"))
"""The rows classified hard (R1 to R7, R10). ``latched`` (start only) is also reported as hard."""

_ROBOT_MODE_ERROR: Final[int] = 9
_STREAMING_MODES: Final = (5, 7)


@dataclass(frozen=True, slots=True)
class GateInputs:
    """The facts of one evaluation, read from one feedback view and the session state.

    ``links_up``: the feedback and dashboard links are up. ``session_ok``: ``session_enabled`` and
    no session reset since the stream started. ``robot_type_ok``: the packet's robot type is the
    model's. ``fresh``: the view is fresh (F1 to F3) at the time of use.

    ``stale_rule``, ``age_ms``, ``lag_ms`` and ``controller_dt_ms`` are not read by the gate: they
    say why the view is not fresh, for the ``stale_feedback`` fault's record (BOARD.md F14, ruling
    93). ``stale_rule`` is the rule that failed (``silent``, ``frozen_clock``, ``backlog``),
    ``None`` when fresh or not known; ``age_ms`` the time since the view was received, ``lag_ms``
    and ``controller_dt_ms`` the view's own. ``drag_status`` is the view's drag flag (R10, Phase
    4); its default 0 passes.
    """

    links_up: bool
    session_ok: bool
    robot_type_ok: bool
    enable_status: int
    error_status: int
    robot_mode: int
    run_queued_cmd: int
    motion_link_up: bool
    stop_latched: bool
    fresh: bool
    stale_rule: str | None = None
    age_ms: float | None = None
    lag_ms: float | None = None
    controller_dt_ms: float | None = None
    drag_status: int = 0  # R10 (Phase 4): the view's drag flag


@dataclass(frozen=True, slots=True)
class GateVerdict:
    """``ready`` with no failure, or the failing row's name and whether it is hard.

    The failing row is the first failing hard row (R1 to R8, then R10), else the soft row R9.
    """

    ready: bool
    failure: str | None  # the name in motion.md 7: first failing hard row, else the soft row
    hard: bool


_READY: Final[GateVerdict] = GateVerdict(ready=True, failure=None, hard=False)


def _is(value: object, expected: int) -> bool:
    """``value`` equals ``expected`` as an integer status; a bool or a non-number never does."""
    return not isinstance(value, bool) and isinstance(value, (int, float)) and value == expected


def _fail(name: str) -> GateVerdict:
    return GateVerdict(ready=False, failure=name, hard=name != "stale_feedback")


def check_gate(inputs: GateInputs, *, starting: bool) -> GateVerdict:
    """The first failing hard row of motion.md 7, else the soft row, or ready.

    Judged R1 to R8, then R10, then R9 (freshness, the only soft row, last).

    ``starting``: the evaluation is for admission or a stream's first tick, where R8 applies.
    During a stream R8 is skipped (a Stop ends the stream through its own path).
    """
    if inputs.links_up is not True or inputs.session_ok is not True:
        return _fail("session")
    if inputs.robot_type_ok is not True:
        return _fail("wrong_robot")
    if not _is(inputs.enable_status, 1):
        return _fail("not_enabled")
    if not _is(inputs.error_status, 0) or _is(inputs.robot_mode, _ROBOT_MODE_ERROR):
        return _fail("alarm")
    if not any(_is(inputs.robot_mode, mode) for mode in _STREAMING_MODES):
        return _fail("mode")
    if not _is(inputs.run_queued_cmd, 1):
        return _fail("queue_stopped")
    if inputs.motion_link_up is not True:
        return _fail("motion_link")
    if starting is not False and inputs.stop_latched is not False:
        return _fail("latched")
    if not _is(inputs.drag_status, 0):
        return _fail("drag")
    if inputs.fresh is not True:
        return _fail("stale_feedback")
    return _READY
