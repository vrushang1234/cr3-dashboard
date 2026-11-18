"""Plan records of one robot (motion.md 13.4; M5 section 7.1).

A plan's status is ``planning``, ``ready``, ``refused``, ``running``, ``done`` or ``void``. The core
publishes one ``plan`` event per change of status, and one per ``PROGRESS_EVENT_S`` of progress
while planning. A ready plan turns ``void`` with ``expired`` ``PLAN_LIFETIME_S`` after it became
ready, with ``used`` when its motion ended short of the end, with ``other_action`` when the
orientation convention it relied on is withdrawn, and with ``arm_moved`` when a start was refused
because the arm is no longer where the plan begins. The last ``PLANS_KEPT`` plans are kept;
every plan is forgotten at a session reset.

Records are immutable. ``PlanBook`` is written only under the robot core's state lock; its
readers (``get``, ``records``) take one reference read of the present mapping and never wait.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final, Literal

if TYPE_CHECKING:
    from backend.control.planner import PlannedPath

__all__ = [
    "PLANS_KEPT",
    "PLAN_LIFETIME_S",
    "PROGRESS_EVENT_S",
    "PlanBook",
    "PlanRecord",
    "PlanStatus",
]

PLANS_KEPT: Final = 8  # motion.md 2
PLAN_LIFETIME_S: Final = 60.0  # session.md 7: plans live 60 s once ready (provisional)
PROGRESS_EVENT_S: Final = 0.25  # one plan event per this much time of progress while planning

_NS_PER_S: Final = 1_000_000_000
_LIFETIME_NS: Final = round(PLAN_LIFETIME_S * _NS_PER_S)

PlanStatus = Literal["planning", "ready", "refused", "running", "done", "void"]


@dataclass(frozen=True, slots=True)
class PlanRecord:
    """One plan as the core keeps it. ``request`` is the api.md ``PlanRequest`` as plain values.

    ``planned`` holds the path while the plan is ready or running and is never published;
    ``summary`` and ``refusal`` are the api.md ``PlanSummary`` and ``PlanRefusal`` as plain values.
    ``epoch`` is the session epoch at admission; ``ready_ns`` the time it became ready.
    """

    plan_id: str
    robot_id: str
    kind: Literal["cartesian_step", "goto_joint", "goto_linear"]
    request: Mapping[str, Any]
    status: PlanStatus
    run_mode: Literal["click", "hold"]
    progress: float
    client_id: str | None
    epoch: int
    created_ns: int
    ready_ns: int | None = None
    summary: Mapping[str, Any] | None = None
    refusal: Mapping[str, Any] | None = None
    void_reason: str | None = None
    planned: PlannedPath | None = None
    used_convention: str | None = None
    motion_id: str | None = None

    def with_status(self, status: PlanStatus, **changes: Any) -> PlanRecord:
        """A copy with ``status`` and the other fields given."""
        return replace(self, status=status, **changes)

    def expired(self, now_ns: int) -> bool:
        """A ready plan whose lifetime has passed."""
        return (
            self.status == "ready"
            and self.ready_ns is not None
            and now_ns - self.ready_ns >= _LIFETIME_NS
        )

    def to_api(self, now_ns: int) -> dict[str, Any]:
        """The api.md ``Plan`` as plain values, ``expires_in_s`` evaluated at ``now_ns``."""
        expires: float | None = None
        if self.status == "ready" and self.ready_ns is not None:
            expires = max(0.0, (self.ready_ns + _LIFETIME_NS - now_ns) / _NS_PER_S)
        return {
            "plan_id": self.plan_id,
            "robot_id": self.robot_id,
            "kind": self.kind,
            "request": dict(self.request),
            "status": self.status,
            "run_mode": self.run_mode,
            "progress": self.progress,
            "expires_in_s": expires,
            "summary": None if self.summary is None else dict(self.summary),
            "refusal": None if self.refusal is None else dict(self.refusal),
            "void_reason": self.void_reason,
        }

    def to_diagnostics(self) -> dict[str, Any]:
        """The record for ``plans.jsonl``: everything but the path's samples."""
        planned = self.planned
        return {
            **self.to_api(self.created_ns),
            "expires_in_s": None,
            "client_id": self.client_id,
            "epoch": self.epoch,
            "created_ns": self.created_ns,
            "ready_ns": self.ready_ns,
            "used_convention": self.used_convention,
            "motion_id": self.motion_id,
            "kinematics_calls": None if planned is None else planned.kinematics_calls,
            "call_ms_median": None if planned is None else planned.call_ms_median,
        }


class PlanBook:
    """The kept plans of one robot, newest last. Written under the state lock only."""

    def __init__(self) -> None:
        self._records: Mapping[str, PlanRecord] = MappingProxyType({})
        self._last_refused: PlanRecord | None = None

    def get(self, plan_id: str) -> PlanRecord | None:
        """The plan ``plan_id``, or None; a reference read that never waits."""
        return self._records.get(plan_id)

    def records(self) -> tuple[PlanRecord, ...]:
        """Every kept plan, oldest first."""
        return tuple(self._records.values())

    @property
    def last_refused(self) -> PlanRecord | None:
        """The most recent refused plan, kept even after it has been forgotten."""
        return self._last_refused

    def put(self, record: PlanRecord) -> None:
        """Add or replace ``record``; the oldest plans beyond ``PLANS_KEPT`` are forgotten."""
        records = dict(self._records)
        if record.plan_id not in records and len(records) >= PLANS_KEPT:
            for plan_id in list(records)[: len(records) - PLANS_KEPT + 1]:
                del records[plan_id]
        records[record.plan_id] = record
        if record.status == "refused":
            self._last_refused = record
        self._records = MappingProxyType(records)

    def forget_all(self) -> tuple[PlanRecord, ...]:
        """Forget every plan (a session reset); returns what was kept."""
        kept = tuple(self._records.values())
        self._records = MappingProxyType({})
        return kept
