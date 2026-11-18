"""The jerk-limited profile on path position ``s`` (motion.md 5.4).

``PathProfile`` wraps ``ruckig.Ruckig(1, period)`` with one degree of freedom, the position ``s``
in samples. No clock reads: each ``step`` advances exactly one period, however late it is called.
Not thread-safe; one motion thread owns each profile.
"""

import math
from dataclasses import dataclass
from typing import Final

from ruckig import (
    ControlInterface,
    InputParameter,
    OutputParameter,
    Result,
    Ruckig,
    RuckigError,
    Trajectory,
)

from backend.control.path import PathLimits

__all__ = ["TICK_PERIOD_S", "PathProfile", "ProfileState", "profile_duration_s"]

TICK_PERIOD_S: Final = 0.030
"""The loop period in s (motion.md 2)."""

# Exceptions a Ruckig call may raise: invalid input, and whatever the binding maps a C++ error to.
_RUCKIG_FAILURES: Final = (RuckigError, RuntimeError, ValueError, ArithmeticError, TypeError)
_ERROR_TEXT_MAX: Final = 300


@dataclass(frozen=True, slots=True)
class ProfileState:
    """The profile after a step: position ``s`` (samples), speed ``v`` (samples/s) and
    acceleration ``a`` (samples/s^2); ``finished`` once the profile is at rest for good."""

    s: float
    v: float
    a: float
    finished: bool


def _finite(value: float, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number, not a bool")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {number!r}")
    return number


def _positive(value: float, name: str) -> float:
    number = _finite(value, name)
    if number <= 0.0:
        raise ValueError(f"{name} must be above 0, got {number!r}")
    return number


def _validate(length: float, limits: PathLimits) -> float:
    """The length as a float after checking it and the limits the profile uses."""
    total = _finite(length, "length")
    if total < 0.0:
        raise ValueError(f"length must be at least 0, got {total!r}")
    _positive(limits.v_s, "limits.v_s")
    _positive(limits.a_s, "limits.a_s")
    _positive(limits.j_s, "limits.j_s")
    _positive(limits.a_stop_s, "limits.a_stop_s")
    _positive(limits.j_stop_s, "limits.j_stop_s")
    return total


def _run_input(length: float, limits: PathLimits) -> InputParameter:
    """The position-interface input from rest at 0 to rest at ``length``."""
    inp = InputParameter(1)
    inp.control_interface = ControlInterface.Position
    inp.current_position = [0.0]
    inp.current_velocity = [0.0]
    inp.current_acceleration = [0.0]
    inp.target_position = [length]
    inp.target_velocity = [0.0]
    inp.target_acceleration = [0.0]
    inp.max_velocity = [limits.v_s]
    inp.max_acceleration = [limits.a_s]
    inp.max_jerk = [limits.j_s]
    return inp


class PathProfile:
    """The run, the planned stop and the freeze of motion.md 5.4.

    - Run: position interface from ``(0, 0, 0)`` to ``(S, 0, 0)`` with limits
      ``(v_s, a_s, j_s)``; one ``update`` and one ``pass_to_input`` per step.
    - ``begin_stop``: velocity interface to speed 0 and acceleration 0 with limits
      ``(a_stop_s, j_stop_s)``, following the same path. Finished when Ruckig reports
      ``Finished``.
    - ``freeze``: the state becomes ``(s, 0, 0)`` and the profile is finished.

    ``s`` is clamped to ``[0, S]`` and never decreases. A Ruckig error (an error result or an
    exception) sets ``error`` and freezes the profile; it never escapes ``step``.

    Raises ``ValueError`` when ``length`` is not finite or is below 0, when a limit the profile
    uses is not finite or not above 0, or when ``period_s`` is not finite or not above 0.
    """

    def __init__(self, length: float, limits: PathLimits, *, period_s: float = 0.030) -> None:
        self._length = _validate(length, limits)
        self._limits = limits
        self._period_s = _positive(period_s, "period_s")
        self._s = 0.0
        self._v = 0.0
        self._a = 0.0
        self._finished = self._length == 0.0
        self._stopping = False
        self._error: str | None = None
        self._otg: Ruckig | None = None
        self._input: InputParameter | None = None
        self._output: OutputParameter | None = None
        if self._finished:
            return
        try:
            self._otg = Ruckig(1, self._period_s)
            self._input = _run_input(self._length, limits)
            self._output = OutputParameter(1)
        except _RUCKIG_FAILURES as exc:
            self._fail(f"Ruckig could not be set up: {exc}")

    @property
    def stopping(self) -> bool:
        """True once ``begin_stop`` has been called."""
        return self._stopping

    @property
    def error(self) -> str | None:
        """Set when Ruckig returned an error result or raised; the profile is then frozen."""
        return self._error

    def _state(self) -> ProfileState:
        """The present state, without advancing."""
        return ProfileState(s=self._s, v=self._v, a=self._a, finished=self._finished)

    def step(self) -> ProfileState:
        """Advance exactly one period and return the new state.

        Once finished (arrived, stopped, frozen or failed) it returns the same ``s`` for ever,
        with zero speed and acceleration.
        """
        if self._finished:
            return self._state()
        otg = self._otg
        inp = self._input
        out = self._output
        if otg is None or inp is None or out is None:
            self._fail("the profile has no Ruckig instance")
            return self._state()
        try:
            result = otg.update(inp, out)
            position = float(out.new_position[0])
            velocity = float(out.new_velocity[0])
            acceleration = float(out.new_acceleration[0])
            out.pass_to_input(inp)
        except _RUCKIG_FAILURES as exc:
            self._fail(f"Ruckig raised {type(exc).__name__}: {exc}")
            return self._state()
        if result not in (Result.Working, Result.Finished):
            self._fail(f"Ruckig returned {result!r}")
            return self._state()
        if not (
            math.isfinite(position) and math.isfinite(velocity) and math.isfinite(acceleration)
        ):
            self._fail("Ruckig returned a non-finite state")
            return self._state()
        self._s = min(self._length, max(self._s, position))
        if result == Result.Finished:
            if not self._stopping:
                self._s = self._length
            self._v = 0.0
            self._a = 0.0
            self._finished = True
        else:
            self._v = velocity
            self._a = acceleration
        return self._state()

    def begin_stop(self) -> None:
        """Start the planned stop on the same path. Idempotent; nothing happens once finished."""
        if self._stopping:
            return
        self._stopping = True
        if self._finished:
            return
        inp = self._input
        if inp is None:
            self._fail("the profile has no Ruckig instance")
            return
        try:
            inp.control_interface = ControlInterface.Velocity
            inp.target_velocity = [0.0]
            inp.target_acceleration = [0.0]
            inp.max_velocity = [self._limits.v_s]
            inp.max_acceleration = [self._limits.a_stop_s]
            inp.max_jerk = [self._limits.j_stop_s]
        except _RUCKIG_FAILURES as exc:
            self._fail(f"Ruckig rejected the stop: {exc}")

    def freeze(self) -> None:
        """Hold the present position with zero speed and acceleration; the profile is finished."""
        self._v = 0.0
        self._a = 0.0
        self._finished = True

    def _fail(self, message: str) -> None:
        if self._error is None:
            # Ruckig's messages span several lines; keep one bounded line.
            self._error = " ".join(message.split())[:_ERROR_TEXT_MAX]
        self.freeze()


def profile_duration_s(length: float, limits: PathLimits) -> float:
    """The duration in s of the run profile, from Ruckig's offline calculation (motion.md 5.4).

    Raises ``ValueError`` for an invalid length or limits, as ``PathProfile`` does, and when
    Ruckig cannot calculate the profile.
    """
    total = _validate(length, limits)
    if total == 0.0:
        return 0.0
    try:
        otg = Ruckig(1)
        trajectory = Trajectory(1)
        result = otg.calculate(_run_input(total, limits), trajectory)
        duration_s = float(trajectory.duration)
    except _RUCKIG_FAILURES as exc:
        raise ValueError(f"Ruckig could not calculate the profile: {exc}") from exc
    if result not in (Result.Working, Result.Finished) or not math.isfinite(duration_s):
        raise ValueError(f"Ruckig could not calculate the profile: {result!r}")
    return duration_s
