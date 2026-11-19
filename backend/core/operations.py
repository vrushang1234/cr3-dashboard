"""Operations: commands whose result must be confirmed from feedback (core.md 7.4).

An ``Operation`` is pure. The core creates one at admission, queues what ``begin`` returns, then
calls ``advance`` every supervisor cycle with the facts it has gathered and queues what that
returns, until the step reports ``succeeded`` or ``failed``. The module reads no clock: time
arrives in ``OperationFacts.now_ns`` (the caller's ``time.perf_counter_ns()``).

Failure codes: ``rejected`` (a rejected reply to a command this operation sent, or one of its
commands dropped unsent while the dashboard link is up), ``timeout`` (at its timeout;
``clear_error`` reports ``alarm`` instead), ``alarm`` (an alarm during ``power_on``, ``enable`` or
``drag_start``)
and ``link_lost`` (the dashboard link dropped, a command this operation sent got no reply, which
closes that link, or one of its commands was dropped unsent while the link is down). ``disable``
keeps waiting through the first two, but an unsent ``disable`` fails like any other (BOARD.md,
rulings after the second Phase 2 review, ruling 18). A dropped feedback link resets the session,
and the core fails the pending operation then (core.md 7.5); the core also fails it with
``stopped`` when Stop is pressed.

No operation succeeds on feedback alone: every command it queued must first have been sent and
answered with ErrorID 0 (a ``disable``'s missing reply to a request that was written counts as
answered, protocol.md 4.2; an unsent one never does, ruling 17), and only then is the feedback
condition looked at (BOARD.md, rulings after the Phase 1 and 2 review, ruling 2). Decisions
about the arm's state are taken on fresh feedback only.

``drag_start`` and ``drag_stop`` (M6 section 6; gripper.md 11.1): ``StartDrag`` and ``StopDrag``,
confirmed by fresh feedback showing ``drag_status`` 1 and 0 respectively.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Final, Literal

__all__ = [
    "CONTINUE_AFTER_MS",
    "ENABLE_HOLD_S",
    "OPERATION_TIMEOUT_S",
    "Operation",
    "OperationFacts",
    "OperationKind",
    "OperationStep",
]

CONTINUE_AFTER_MS: Final[int] = 300
"""During ``enable``, the queue-resume command is sent once if ``enable_status == 1`` and
``run_queued_cmd == 0`` have held this long on fresh feedback (M4 section 2)."""

ENABLE_HOLD_S: Final[float] = 0.2
"""``enable`` succeeds when its confirmation has held this long without a break."""

_NS_PER_MS: Final[int] = 1_000_000
_NS_PER_S: Final[int] = 1_000_000_000

_MODE_DISABLED: Final[int] = 4
_MODE_ENABLED: Final[int] = 5
_MODE_ERROR: Final[int] = 9


class OperationKind(Enum):
    """The seven values of ``OperationInfo.kind`` (api.md 4)."""

    POWER_ON = "power_on"
    ENABLE = "enable"
    DISABLE = "disable"
    CLEAR_ERROR = "clear_error"
    CLEAR_STOP = "clear_stop"
    DRAG_START = "drag_start"
    DRAG_STOP = "drag_stop"


OPERATION_TIMEOUT_S: Final[Mapping[OperationKind, float]] = MappingProxyType(
    {
        OperationKind.POWER_ON: 30.0,
        OperationKind.ENABLE: 10.0,
        OperationKind.DISABLE: 5.0,
        OperationKind.CLEAR_ERROR: 3.0,
        OperationKind.CLEAR_STOP: 2.0,
        OperationKind.DRAG_START: 3.0,
        OperationKind.DRAG_STOP: 3.0,
    }
)

# Command names an operation queues (M4 section 5).
_POWER_ON: Final = "PowerOn"
_ENABLE_ROBOT: Final = "EnableRobot"
_DISABLE_ROBOT: Final = "DisableRobot"
_CLEAR_ERROR: Final = "ClearError"
_GET_ERROR_ID: Final = "GetErrorID"
_CONTINUE: Final = "Continue"
_START_DRAG: Final = "StartDrag"
_STOP_DRAG: Final = "StopDrag"

# The kinds an alarm fails with ``alarm`` (core.md 7.4; M6 section 6 for drag_start).
_FAILS_ON_ALARM: Final[frozenset[OperationKind]] = frozenset(
    {OperationKind.POWER_ON, OperationKind.ENABLE, OperationKind.DRAG_START}
)

ReplyResult = Literal["ok", "rejected", "no_reply", "unsent"]
DoneOutcome = Literal["succeeded", "failed"]


@dataclass(frozen=True, slots=True)
class OperationFacts:
    """What the core knows at one supervisor cycle.

    ``replies`` lists the replies to this robot's commands since the previous call, oldest first:
    ``(command name, "ok" | "rejected" | "no_reply" | "unsent")``; ``unsent``: the core dropped
    the queued command without sending it.
    """

    now_ns: int
    fresh: bool
    dashboard_up: bool
    robot_mode: int
    enable_status: int
    error_status: int
    run_queued_cmd: int
    drag_status: int
    replies: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class OperationStep:
    """What to do now: commands to queue, in order, and whether the operation has ended."""

    send: tuple[str, ...]
    done: DoneOutcome | None
    code: str | None  # when failed: "timeout", "rejected", "link_lost", "alarm"


_NOTHING: Final[OperationStep] = OperationStep(send=(), done=None, code=None)


class Operation:
    """One pending operation; created by the core at admission. Not thread-safe: one owner."""

    kind: OperationKind
    operation_id: str
    t_start_ns: int
    timeout_s: float

    def __init__(self, kind: OperationKind, *, operation_id: str, now_ns: int) -> None:
        self.kind = kind
        self.operation_id = operation_id
        self.t_start_ns = now_ns
        self.timeout_s = OPERATION_TIMEOUT_S[kind]
        self._deadline_ns: int = now_ns + round(self.timeout_s * _NS_PER_S)
        self._begun: bool = False
        self._sent: set[str] = set()
        self._answered: set[str] = set()  # sent and answered with ErrorID 0
        self._result: OperationStep | None = None
        # enable
        self._paused_since_ns: int | None = None
        self._resume_sent: bool = False
        self._hold_since_ns: int | None = None
        # clear_error
        self._clear_reply_ok: bool = False
        # clear_stop
        self._clear_stop_decided: bool = False

    @property
    def result(self) -> OperationStep | None:
        """The final step once the operation has ended, else ``None``."""
        return self._result

    def begin(self) -> OperationStep:
        """The commands to queue at admission. Called once, before the first ``advance``."""
        if self._begun:
            raise RuntimeError(f"Operation {self.operation_id} has already begun.")
        self._begun = True
        match self.kind:
            case OperationKind.POWER_ON:
                return self._send(_POWER_ON)
            case OperationKind.ENABLE:
                return self._send(_ENABLE_ROBOT)
            case OperationKind.DISABLE:
                return self._send(_DISABLE_ROBOT)
            case OperationKind.CLEAR_ERROR:
                return self._send(_CLEAR_ERROR, _GET_ERROR_ID)
            case OperationKind.DRAG_START:
                return self._send(_START_DRAG)
            case OperationKind.DRAG_STOP:
                return self._send(_STOP_DRAG)
            case _:
                # clear_stop decides on its first fresh feedback in ``advance``: whether the
                # queue must be resumed depends on facts ``begin`` is not given.
                return _NOTHING

    def advance(self, facts: OperationFacts) -> OperationStep:
        """One supervisor cycle. After the operation has ended, returns its final step again."""
        if not self._begun:
            raise RuntimeError(f"Operation {self.operation_id} was advanced before it began.")
        if self._result is not None:
            return OperationStep(send=(), done=self._result.done, code=self._result.code)

        failure = self._reply_failure(facts)
        if failure is not None:
            return self._finish("failed", failure)
        if not facts.dashboard_up and self.kind is not OperationKind.DISABLE:
            return self._finish("failed", "link_lost")
        if self.kind in _FAILS_ON_ALARM and _alarm(facts):
            return self._finish("failed", "alarm")

        match self.kind:
            case OperationKind.POWER_ON:
                step = self._advance_power_on(facts)
            case OperationKind.ENABLE:
                step = self._advance_enable(facts)
            case OperationKind.DISABLE:
                step = self._advance_disable(facts)
            case OperationKind.CLEAR_ERROR:
                step = self._advance_clear_error(facts)
            case OperationKind.DRAG_START:
                step = self._advance_drag(facts, drag_status=1)
            case OperationKind.DRAG_STOP:
                step = self._advance_drag(facts, drag_status=0)
            case _:
                step = self._advance_clear_stop(facts)
        if step.done is not None:
            return step
        if facts.now_ns >= self._deadline_ns:
            # Nothing more is sent once the operation has failed.
            code = "alarm" if self.kind is OperationKind.CLEAR_ERROR else "timeout"
            return self._finish("failed", code)
        return step

    # -- per kind ----------------------------------------------------------------------------

    def _advance_power_on(self, facts: OperationFacts) -> OperationStep:
        if self._all_answered() and facts.fresh and facts.robot_mode == _MODE_DISABLED:
            return self._finish("succeeded", None)
        return _NOTHING

    def _advance_enable(self, facts: OperationFacts) -> OperationStep:
        now_ns = facts.now_ns
        send: tuple[str, ...] = ()

        # Resume the queue once if the arm is enabled but the queue has stayed stopped.
        if facts.fresh and facts.enable_status == 1 and facts.run_queued_cmd == 0:
            if self._paused_since_ns is None:
                self._paused_since_ns = now_ns
            if (
                not self._resume_sent
                and now_ns - self._paused_since_ns >= CONTINUE_AFTER_MS * _NS_PER_MS
            ):
                self._resume_sent = True
                send = self._send(_CONTINUE).send
        else:
            self._paused_since_ns = None

        # The confirmation must hold on fresh feedback without a break.
        confirmed = (
            self._all_answered()
            and facts.fresh
            and facts.enable_status == 1
            and facts.robot_mode == _MODE_ENABLED
            and facts.run_queued_cmd == 1
        )
        if not confirmed:
            self._hold_since_ns = None
            return OperationStep(send=send, done=None, code=None)
        if self._hold_since_ns is None:
            self._hold_since_ns = now_ns
        if now_ns - self._hold_since_ns >= round(ENABLE_HOLD_S * _NS_PER_S):
            done = self._finish("succeeded", None)
            return OperationStep(send=send, done=done.done, code=done.code)
        return OperationStep(send=send, done=None, code=None)

    def _advance_disable(self, facts: OperationFacts) -> OperationStep:
        if self._all_answered() and facts.fresh and facts.enable_status == 0:
            return self._finish("succeeded", None)
        return _NOTHING

    def _advance_clear_error(self, facts: OperationFacts) -> OperationStep:
        if (
            self._clear_reply_ok
            and self._all_answered()
            and facts.fresh
            and facts.error_status == 0
            and facts.robot_mode != _MODE_ERROR
        ):
            return self._finish("succeeded", None)
        return _NOTHING

    def _advance_drag(self, facts: OperationFacts, *, drag_status: int) -> OperationStep:
        if self._all_answered() and facts.fresh and facts.drag_status == drag_status:
            return self._finish("succeeded", None)
        return _NOTHING

    def _advance_clear_stop(self, facts: OperationFacts) -> OperationStep:
        if not facts.fresh:
            return _NOTHING
        if not self._clear_stop_decided:
            self._clear_stop_decided = True
            if facts.enable_status == 1 and facts.run_queued_cmd == 0:
                return self._send(_CONTINUE)
            return self._finish("succeeded", None)
        if self._all_answered() and facts.run_queued_cmd == 1:
            return self._finish("succeeded", None)
        return _NOTHING

    # -- helpers -----------------------------------------------------------------------------

    def _reply_failure(self, facts: OperationFacts) -> str | None:
        """The failure code a reply to one of this operation's commands implies, if any."""
        for name, result in facts.replies:
            if name not in self._sent:
                continue
            if result == "rejected":
                return "rejected"
            if result == "unsent":
                # Dropped from the queue unsent; when the dashboard link has gone, that is why
                # (ruling 18: for every kind, disable included).
                return "rejected" if facts.dashboard_up else "link_lost"
            if result == "no_reply":
                if self.kind is not OperationKind.DISABLE:
                    return "link_lost"
                self._answered.add(name)  # protocol.md 4.2: a disable may get no reply
            if result == "ok":
                self._answered.add(name)
                if name == _CLEAR_ERROR:
                    self._clear_reply_ok = True
        return None

    def _all_answered(self) -> bool:
        """Every command this operation queued was sent and answered (ruling 2)."""
        return self._sent <= self._answered

    def _send(self, *names: str) -> OperationStep:
        self._sent.update(names)
        return OperationStep(send=names, done=None, code=None)

    def _finish(self, done: DoneOutcome, code: str | None) -> OperationStep:
        self._result = OperationStep(send=(), done=done, code=code)
        return self._result


def _alarm(facts: OperationFacts) -> bool:
    """An alarm is present (core.md 7.2 rule D3)."""
    return facts.error_status == 1 or facts.robot_mode == _MODE_ERROR
