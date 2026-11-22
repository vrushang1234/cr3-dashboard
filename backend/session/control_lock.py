"""The per-robot control lock and Take Over (``session.md`` 5, M4 task file section 6).

Pure event-loop objects: no clock is read here. Every method that depends on time takes
``now_ns``, a ``time.perf_counter_ns()`` value supplied by the caller. Used from the web layer's
event loop only.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal

__all__ = [
    "CONTROL_SILENCE_S",
    "DRAG_TAKE_OVER_AT_ROBOT_MESSAGE",
    "DRAG_TAKE_OVER_MESSAGE",
    "LOCK_GRACE_S",
    "TAKE_OVER_TIMEOUT_S",
    "ControlLocks",
    "LockChange",
    "LockResult",
    "LockView",
]

LOCK_GRACE_S: Final = 5.0
TAKE_OVER_TIMEOUT_S: Final = 3.0
CONTROL_SILENCE_S: Final = 5.0
# M6 section 9.2, BOARD.md ruling 117(b): the words of a take-over refused in drag mode. They
# offer Stop only where Stop sends StopDrag() (``power`` and ``drag`` granted); elsewhere drag
# mode is turned off at the robot (the rule of BOARD.md ruling 167(c), core.md 7.6).
DRAG_TAKE_OVER_MESSAGE: Final = "drag mode is on: end it in the tab that has control, or press Stop"
DRAG_TAKE_OVER_AT_ROBOT_MESSAGE: Final = "drag mode is on: turn it off at the robot"

_LOCK_GRACE_NS: Final = round(LOCK_GRACE_S * 1e9)
_TAKE_OVER_TIMEOUT_NS: Final = round(TAKE_OVER_TIMEOUT_S * 1e9)

_LOCK_HELD: Final = "lock_held"
_HALT_FAILED: Final = "halt_failed"
_NOT_LOCK_HOLDER: Final = "not_lock_holder"
_STATE_REFUSED: Final = "state_refused"

LockHow = Literal["automatic", "requested", "take_over", "released", "expired"]


@dataclass(frozen=True, slots=True)
class LockView:
    """One robot's lock as the API shows it."""

    robot_id: str
    available: bool
    holder_client_id: str | None
    holder_label: str | None
    since_ns: int | None
    in_grace: bool
    take_over_by: str | None


@dataclass(frozen=True, slots=True)
class LockChange:
    """A change of holder, published as a ``control_lock`` event."""

    robot_id: str
    how: LockHow
    holder_client_id: str | None
    previous_client_id: str | None


@dataclass(frozen=True, slots=True)
class LockResult:
    """The answer to a lock request. ``code`` is ``lock_held``, ``halt_failed``,
    ``not_lock_holder``, ``state_refused`` (a take-over in drag mode) or the ``power``
    capability's reason; ``None`` when ``ok``."""

    ok: bool
    code: str | None
    change: LockChange | None


@dataclass(slots=True)
class _Lock:
    holder: str | None = None
    holder_label: str | None = None
    since_ns: int | None = None
    grace_from_ns: int | None = None  # set while the holder is disconnected
    take_over_by: str | None = None
    take_over_label: str | None = None
    take_over_from_ns: int | None = None


class ControlLocks:
    """The control locks of every robot. Server start: all locks free.

    ``availability`` maps each robot id to ``None`` when it has a lock, or to the reason its
    ``power`` capability is not available; such a robot refuses every request with that reason.
    """

    def __init__(self, availability: Mapping[str, str | None]) -> None:
        self._reasons: dict[str, str | None] = dict(availability)
        self._locks: dict[str, _Lock] = {robot_id: _Lock() for robot_id in self._reasons}
        self._connected: dict[str, str] = {}  # client id -> label

    # ------------------------------------------------------------------ queries

    def view(self, robot_id: str) -> LockView:
        """The robot's lock. Raises ``KeyError`` for an unknown robot id."""
        lock = self._locks[robot_id]
        if self._reasons[robot_id] is not None:
            return LockView(robot_id, False, None, None, None, False, None)
        return LockView(
            robot_id=robot_id,
            available=True,
            holder_client_id=lock.holder,
            holder_label=lock.holder_label,
            since_ns=lock.since_ns,
            in_grace=lock.grace_from_ns is not None,
            take_over_by=lock.take_over_by,
        )

    def holds(self, robot_id: str, client_id: str, *, connected: bool, synced: bool) -> bool:
        """True only if ``client_id`` holds the robot's lock, is not in its grace period, and the
        caller reports an open, time-synced control connection for it."""
        if self._reasons.get(robot_id, "unknown robot") is not None:
            return False
        lock = self._locks[robot_id]
        return (
            lock.holder == client_id
            and lock.grace_from_ns is None
            and connected is True
            and synced is True
        )

    # ------------------------------------------------------------------ connections

    def on_connect(self, client_id: str, label: str, now_ns: int) -> tuple[LockChange, ...]:
        """A control connection completed ``hello``.

        A holder in its grace period keeps its lock (no change is returned for that). Every
        other free lock of an available robot, with no take-over pending, goes to this client.
        """
        self._connected[client_id] = label
        changes: list[LockChange] = []
        for robot_id, lock in self._locks.items():
            if self._reasons[robot_id] is not None:
                continue
            if lock.holder == client_id:
                lock.grace_from_ns = None
                lock.holder_label = label
            elif lock.holder is None and lock.take_over_by is None:
                changes.append(self._grant(robot_id, client_id, label, "automatic", now_ns))
        return tuple(changes)

    def on_disconnect(self, client_id: str, now_ns: int) -> None:
        """The client's control connection closed: each lock it holds enters its grace period."""
        self._connected.pop(client_id, None)
        for lock in self._locks.values():
            if lock.holder == client_id and lock.grace_from_ns is None:
                lock.grace_from_ns = now_ns

    def tick(self, now_ns: int) -> tuple[LockChange, ...]:
        """Free every lock whose grace period has run for ``LOCK_GRACE_S`` or longer."""
        changes: list[LockChange] = []
        for robot_id, lock in self._locks.items():
            if lock.grace_from_ns is not None and now_ns - lock.grace_from_ns >= _LOCK_GRACE_NS:
                changes.append(self._free(robot_id, "expired"))
        return tuple(changes)

    # ------------------------------------------------------------------ requests

    def request(self, robot_id: str, client_id: str, now_ns: int) -> LockResult:
        """``lock_request``: granted if the lock is free and no take-over is pending."""
        refused = self._unavailable(robot_id)
        if refused is not None:
            return refused
        lock = self._locks[robot_id]
        if lock.holder == client_id:
            return LockResult(True, None, None)
        if lock.holder is not None or lock.take_over_by is not None:
            return LockResult(False, _LOCK_HELD, None)
        label = self._connected.get(client_id)
        return LockResult(True, None, self._grant(robot_id, client_id, label, "requested", now_ns))

    def release(self, robot_id: str, client_id: str, now_ns: int) -> LockResult:  # noqa: ARG002
        """``lock_release``: only the holder may release; the lock is then free.

        ``now_ns`` is part of the specified signature; a release does not depend on time."""
        refused = self._unavailable(robot_id)
        if refused is not None:
            return refused
        if self._locks[robot_id].holder != client_id:
            return LockResult(False, _NOT_LOCK_HOLDER, None)
        return LockResult(True, None, self._free(robot_id, "released"))

    def begin_take_over(
        self, robot_id: str, client_id: str, now_ns: int, *, drag_on: bool = False
    ) -> LockResult:
        """``take_over``: start one. Refused ``state_refused`` while the robot is in drag mode
        (``drag_on``; ruling 117(b)), then ``lock_held`` for the holder or while another
        take-over is pending. On ``ok`` the caller submits ``halt`` and calls
        ``poll_take_over`` every 50 ms."""
        refused = self._unavailable(robot_id)
        if refused is not None:
            return refused
        if drag_on is not False:
            return LockResult(False, _STATE_REFUSED, None)
        lock = self._locks[robot_id]
        if lock.holder == client_id or lock.take_over_by is not None:
            return LockResult(False, _LOCK_HELD, None)
        lock.take_over_by = client_id
        lock.take_over_label = self._connected.get(client_id)
        lock.take_over_from_ns = now_ns
        return LockResult(True, None, None)

    def poll_take_over(
        self,
        robot_id: str,
        *,
        at_rest: bool,
        stream_active: bool,
        now_ns: int,
        drag_on: bool = False,
    ) -> LockResult | None:
        """``None`` while waiting. With the robot in drag mode (``drag_on``; ruling 117(b)) the
        pending take-over ends ``state_refused`` and the lock stays where it is. At
        ``TAKE_OVER_TIMEOUT_S`` or later: ``halt_failed``, and the lock stays where it is (the
        caller then issues ``stop``). Before that, at rest with no stream: the lock passes to the
        requester (change ``take_over``).

        Raises ``RuntimeError`` if no take-over is pending for the robot.
        """
        lock = self._locks[robot_id]
        requester = lock.take_over_by
        started_ns = lock.take_over_from_ns
        if requester is None or started_ns is None:
            raise RuntimeError(f"No take-over is pending for robot {robot_id}.")
        if drag_on is not False:
            self._clear_take_over(lock)
            return LockResult(False, _STATE_REFUSED, None)
        if now_ns - started_ns >= _TAKE_OVER_TIMEOUT_NS:
            self._clear_take_over(lock)
            return LockResult(False, _HALT_FAILED, None)
        if at_rest is not True or stream_active is not False:
            return None
        label = self._connected.get(requester, lock.take_over_label)
        self._clear_take_over(lock)
        change = self._grant(robot_id, requester, label, "take_over", now_ns)
        if requester not in self._connected:
            # The requester left while waiting: it holds the lock in its grace period.
            lock.grace_from_ns = now_ns
        return LockResult(True, None, change)

    # ------------------------------------------------------------------ internals

    def _unavailable(self, robot_id: str) -> LockResult | None:
        reason = self._reasons[robot_id]
        if reason is not None:
            return LockResult(False, reason, None)
        return None

    def _grant(
        self, robot_id: str, client_id: str, label: str | None, how: LockHow, now_ns: int
    ) -> LockChange:
        lock = self._locks[robot_id]
        previous = lock.holder
        lock.holder = client_id
        lock.holder_label = label
        lock.since_ns = now_ns
        lock.grace_from_ns = None
        return LockChange(robot_id, how, client_id, previous)

    def _free(self, robot_id: str, how: LockHow) -> LockChange:
        lock = self._locks[robot_id]
        previous = lock.holder
        lock.holder = None
        lock.holder_label = None
        lock.since_ns = None
        lock.grace_from_ns = None
        return LockChange(robot_id, how, None, previous)

    @staticmethod
    def _clear_take_over(lock: _Lock) -> None:
        lock.take_over_by = None
        lock.take_over_label = None
        lock.take_over_from_ns = None
