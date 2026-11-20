"""The Stop sequence and its escalation (motion.md 12).

``StopSequencer`` is a pure state machine. The caller passes the time and the facts in on every
call and carries out the actions it returns; the module never reads a clock, never touches a
socket and imports nothing but the standard library.

The dashboard's Stop is an operator convenience. It is not a safety function: the physical
emergency stop is. The last rung of this sequence therefore asks the operator to press it.

Phases, in order (``PHASES``):

| Phase          | On entry                       | To at_rest when          | Escalates when     |
|----------------|--------------------------------|--------------------------|--------------------|
| planned_stop   | SEND_STOP_DRAG if drag is ours | motionless and no stream | armed, after 1.5 s |
| reset_robot    | ABORT_STREAM, SEND_RESET (1)   | motionless               | after 1.0 s        |
| disable_robot  | SEND_DISABLE                   | motionless               | after 1.5 s        |
| estop_required | (the UI shows the instruction) | motionless               | never              |
| at_rest        | --                             | --                       | --                 |

(1) A fault latch enters ``reset_robot`` directly, with these actions, at the latch.

An unarmed sequence does not escalate while the arm stays still. It becomes armed as soon as
fresh feedback shows the arm moving (or a stream becomes active), and then escalates on the
normal schedule counted from that moment, so an arm seen moving after Stop is never left
without escalation.

Two kinds of latch (BOARD.md ruling 74). The caller says which: a Stop the operator pressed, and
Take Over, start in ``planned_stop`` (``latch(cause, inputs)``); a Stop latched by a motion fault
or because the core ended a stream (ruling 73) starts at the reset rung
(``latch(cause, inputs, fault=True)``): ``ABORT_STREAM`` and ``SEND_RESET`` are returned by the
latch call itself, so the controller's last target is cleared at once, and the sequence goes on
from ``reset_robot`` as specified. A fault latch is always armed. Each action is still issued at
most once per run of the sequence (a restart begins a new run), so the reset of a fault latch is
never sent again by the escalation.

A fault latch while an operator latch's ``planned_stop`` is running (BOARD.md ruling 84) does
not restart the sequence but takes it to the reset rung at once, counted from the fault, with
the first cause kept; a second operator latch changes nothing.

Timing: each rung's deadline is computed once, from the deadline of the rung before it, so the
worst case from the latch to ``estop_required`` is exactly the sum of the rung timeouts passed
through, however the calls are spaced: for an operator latch the three rungs (4.0 s with the
defaults); for a fault latch, whose reset rung is counted from the latch, the reset and disable
rungs only (2.5 s with the defaults), never longer than for an operator latch. At most one phase
change happens per call, so every rung's command is issued on its own call (a fault latch's
reset is the latch call's).
"""

import math
from dataclasses import dataclass
from enum import Enum
from typing import Final

__all__ = [
    "PHASES",
    "STOP_DISABLE_TIMEOUT_S",
    "STOP_PLANNED_TIMEOUT_S",
    "STOP_RESET_TIMEOUT_S",
    "StopAction",
    "StopInputs",
    "StopSequencer",
    "StopStatus",
]

PHASES: Final = ("planned_stop", "reset_robot", "disable_robot", "estop_required", "at_rest")
"""The values of ``StopPhase``, in the order the sequence passes through them."""

STOP_PLANNED_TIMEOUT_S: Final[float] = 1.5  # motion.md 2; provisional
STOP_RESET_TIMEOUT_S: Final[float] = 1.0  # motion.md 2
STOP_DISABLE_TIMEOUT_S: Final[float] = 1.5  # motion.md 2

_PLANNED_STOP: Final = "planned_stop"
_RESET_ROBOT: Final = "reset_robot"
_DISABLE_ROBOT: Final = "disable_robot"
_ESTOP_REQUIRED: Final = "estop_required"
_AT_REST: Final = "at_rest"

_NS_PER_S: Final[int] = 1_000_000_000


class StopAction(Enum):
    """What the caller must do. Each action is returned at most once per run of the sequence
    (a restart begins a new run)."""

    ABORT_STREAM = "abort_stream"
    SEND_STOP_DRAG = "send_stop_drag"
    SEND_RESET = "send_reset"
    SEND_DISABLE = "send_disable"


@dataclass(frozen=True, slots=True)
class StopInputs:
    """The facts of one call.

    ``now_ns`` is the caller's ``time.perf_counter_ns()``. ``motionless`` is the reader's rest rule
    (core.md 4.3) without its "no stream" clause; ``None`` means feedback is not fresh, which
    counts as not motionless.
    """

    now_ns: int
    stream_active: bool
    motionless: bool | None  # None: feedback is not fresh
    drag_ours: bool


@dataclass(frozen=True, slots=True)
class StopStatus:
    """The sequencer's state. Every field but ``latched`` is ``None`` / false when not latched."""

    latched: bool
    phase: str | None  # one of PHASES while latched
    cause: str | None
    armed: bool
    phase_since_ns: int | None


_UNLATCHED: Final[StopStatus] = StopStatus(
    latched=False, phase=None, cause=None, armed=False, phase_since_ns=None
)


def _timeout_ns(name: str, value_s: float) -> int:
    if not math.isfinite(value_s) or value_s <= 0.0:
        raise ValueError(f"The stop rung timeout {name} must be a positive number of seconds.")
    return round(value_s * _NS_PER_S)


class StopSequencer:
    """The Stop latch's escalation ladder (motion.md 12).

    ``latch`` starts a sequence in ``planned_stop`` (a fault latch: in ``reset_robot``);
    ``advance`` is called by the supervisor every 20 ms; ``clear`` ends a sequence that has
    reached ``at_rest``. Not thread-safe: one owner.
    """

    def __init__(
        self,
        *,
        planned_timeout_s: float = STOP_PLANNED_TIMEOUT_S,
        reset_timeout_s: float = STOP_RESET_TIMEOUT_S,
        disable_timeout_s: float = STOP_DISABLE_TIMEOUT_S,
    ) -> None:
        self._rung_ns: Final[dict[str, int]] = {
            _PLANNED_STOP: _timeout_ns("planned_timeout_s", planned_timeout_s),
            _RESET_ROBOT: _timeout_ns("reset_timeout_s", reset_timeout_s),
            _DISABLE_ROBOT: _timeout_ns("disable_timeout_s", disable_timeout_s),
        }
        self._status: StopStatus = _UNLATCHED
        self._issued: set[StopAction] = set()

    @property
    def status(self) -> StopStatus:
        """The present state; an immutable record."""
        return self._status

    def latch(
        self, cause: str, inputs: StopInputs, *, fault: bool = False
    ) -> tuple[StopAction, ...]:
        """Set the latch and start the sequence.

        ``fault`` false (the operator's Stop, Take Over): the sequence starts in ``planned_stop``
        and is armed if a stream is active, drag mode of ours is on, or fresh feedback shows the
        arm not motionless. ``fault`` true (a motion fault, or a stream the core ended, BOARD.md
        rulings 73 and 74): the sequence starts in ``reset_robot``, armed, counted from
        ``inputs.now_ns``, and returns ``ABORT_STREAM`` and ``SEND_RESET`` (after
        ``SEND_STOP_DRAG`` if drag mode of ours is on).

        A latch while already latched keeps the first cause. An operator latch then changes
        nothing and returns no action. A fault latch while the sequence is in ``planned_stop``
        (BOARD.md ruling 84) moves it to ``reset_robot`` at once, armed, counted from
        ``inputs.now_ns``, and returns ``ABORT_STREAM`` and ``SEND_RESET`` (those not yet issued);
        in any later phase it changes nothing.
        """
        status = self._status
        if status.latched:
            if not fault or status.phase != _PLANNED_STOP:
                return ()
            self._status = StopStatus(
                latched=True,
                phase=_RESET_ROBOT,
                cause=status.cause,
                armed=True,
                phase_since_ns=inputs.now_ns,
            )
            return self._issue(StopAction.ABORT_STREAM, StopAction.SEND_RESET)
        armed = fault or inputs.stream_active or inputs.drag_ours or inputs.motionless is False
        self._status = StopStatus(
            latched=True,
            phase=_RESET_ROBOT if fault else _PLANNED_STOP,
            cause=cause,
            armed=armed,
            phase_since_ns=inputs.now_ns,
        )
        self._issued = set()
        actions: list[StopAction] = []
        if inputs.drag_ours:
            actions.append(StopAction.SEND_STOP_DRAG)
        if fault:
            actions += (StopAction.ABORT_STREAM, StopAction.SEND_RESET)
        return self._issue(*actions)

    def advance(self, inputs: StopInputs) -> tuple[StopAction, ...]:
        """One supervisor cycle: at most one phase change, and the actions of the phase entered.

        Leaving to ``at_rest`` is checked before escalation. Returns nothing when not latched.
        """
        status = self._status
        if not status.latched or status.phase == _AT_REST:
            return ()
        phase = status.phase
        since_ns = status.phase_since_ns
        if phase is None or since_ns is None:  # never: both are set whenever latched
            raise RuntimeError("The stop sequence lost its phase.")

        motionless = inputs.motionless is True  # unknown counts as not motionless
        if phase == _PLANNED_STOP:
            if motionless and not inputs.stream_active:
                return self._enter(_AT_REST, inputs.now_ns)
            if not status.armed:
                if inputs.motionless is False or inputs.stream_active:
                    # The arm was idle when Stop was pressed but is now seen moving: arm the
                    # sequence, counting the first rung from this moment.
                    self._status = StopStatus(
                        latched=True,
                        phase=_PLANNED_STOP,
                        cause=status.cause,
                        armed=True,
                        phase_since_ns=inputs.now_ns,
                    )
                return ()
            if self._rung_expired(phase, since_ns, inputs.now_ns):
                return self._enter(
                    _RESET_ROBOT,
                    since_ns + self._rung_ns[phase],
                    StopAction.ABORT_STREAM,
                    StopAction.SEND_RESET,
                )
            return ()
        if motionless:
            return self._enter(_AT_REST, inputs.now_ns)
        if phase == _RESET_ROBOT and self._rung_expired(phase, since_ns, inputs.now_ns):
            return self._enter(
                _DISABLE_ROBOT, since_ns + self._rung_ns[phase], StopAction.SEND_DISABLE
            )
        if phase == _DISABLE_ROBOT and self._rung_expired(phase, since_ns, inputs.now_ns):
            return self._enter(_ESTOP_REQUIRED, since_ns + self._rung_ns[phase])
        return ()  # estop_required never escalates

    def restart(self, now_ns: int) -> tuple[StopAction, ...]:
        """Start the sequence of the present latch again from its first rung (BOARD.md ruling
        134: drag mode seen on under a latched Stop at rest). The latch and its cause are kept;
        the sequence is in ``planned_stop``, armed, counted from ``now_ns``, and every action may
        be issued once more; returns ``SEND_STOP_DRAG``. ``ValueError`` unless at ``at_rest``.
        """
        status = self._status
        if status.phase != _AT_REST:
            raise ValueError("The stop sequence can be started again only from at_rest.")
        self._status = StopStatus(
            latched=True,
            phase=_PLANNED_STOP,
            cause=status.cause,
            armed=True,
            phase_since_ns=now_ns,
        )
        self._issued = set()
        return self._issue(StopAction.SEND_STOP_DRAG)

    def clear(self) -> None:
        """End the sequence and release the latch.

        ``ValueError`` unless the phase is ``at_rest``.
        """
        if self._status.phase != _AT_REST:
            raise ValueError("The Stop can be cleared only once the arm is at rest.")
        self._status = _UNLATCHED
        self._issued = set()

    # -- internals ---------------------------------------------------------------------------

    def _rung_expired(self, phase: str, since_ns: int, now_ns: int) -> bool:
        return now_ns - since_ns >= self._rung_ns[phase]

    def _enter(self, phase: str, since_ns: int, *actions: StopAction) -> tuple[StopAction, ...]:
        old = self._status
        self._status = StopStatus(
            latched=True,
            phase=phase,
            cause=old.cause,
            armed=old.armed,
            phase_since_ns=since_ns,
        )
        return self._issue(*actions)

    def _issue(self, *actions: StopAction) -> tuple[StopAction, ...]:
        fresh = tuple(action for action in actions if action not in self._issued)
        self._issued.update(fresh)
        return fresh
