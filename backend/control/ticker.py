"""The periodic ticker of the motion loop and the timing self-test (core.md 13.1).

Tick k is due at ``t0 + k * period``, where ``t0`` is the clock reading taken by ``start()``;
tick 0 is therefore due at once. Deadlines are absolute, so a late wake-up never shifts the ones
after it. ``wait_next()`` sleeps until the next due time; it never busy-waits.

Missed deadlines are skipped, never delivered in a burst. After a tick that woke at ``w``, the
next tick is the first one whose due time is at least half a period after ``w``. This is the
first deadline still ahead (core.md 13.1) whenever the wake-up was at most half a period late;
after a later wake-up the deadline that would follow too closely is skipped as well, so two ticks
are never closer together than half a period. Skipped deadlines are counted in the next tick.
"""

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

__all__ = ["PeriodicTicker", "Tick"]

_NS_PER_S: Final[int] = 1_000_000_000


@dataclass(frozen=True, slots=True)
class Tick:
    """One tick returned by ``PeriodicTicker.wait_next``."""

    index: int  # the tick number of this deadline
    due_ns: int
    woke_ns: int
    skipped: int  # deadlines passed over since the previous tick


class PeriodicTicker:
    """Wakes at absolute deadlines ``t0 + k * period``, skipping the ones it missed."""

    def __init__(
        self,
        period_s: float,
        *,
        clock_ns: Callable[[], int] = time.perf_counter_ns,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not math.isfinite(period_s) or period_s <= 0.0:
            raise ValueError(
                f"The tick period must be a positive number of seconds, not {period_s}."
            )
        period_ns = round(period_s * _NS_PER_S)
        if period_ns <= 0:
            raise ValueError(f"The tick period {period_s} s is shorter than one nanosecond.")
        self._period_ns: int = period_ns
        self._clock_ns = clock_ns
        self._sleep = sleep
        self._t0_ns: int | None = None
        self._next_index: int = 0
        self._previous_index: int = -1

    def start(self) -> None:
        """Take ``t0`` from the clock. Tick 0 is due at ``t0``. Calling it again starts over."""
        self._t0_ns = self._clock_ns()
        self._next_index = 0
        self._previous_index = -1

    def wait_next(self) -> Tick:
        """Sleep until the next due time and return that tick."""
        t0_ns = self._t0_ns
        if t0_ns is None:
            raise RuntimeError("PeriodicTicker.start() must be called before wait_next().")
        period_ns = self._period_ns
        index = self._next_index
        due_ns = t0_ns + index * period_ns

        now_ns = self._clock_ns()
        while now_ns < due_ns:
            self._sleep((due_ns - now_ns) / _NS_PER_S)
            now_ns = self._clock_ns()

        skipped = index - self._previous_index - 1
        self._previous_index = index
        # The next tick: the first index after this one whose due time is at least half a period
        # after this wake-up, i.e. index j >= (woke - t0 + period / 2) / period, rounded up.
        first_far_enough = -((-(2 * (now_ns - t0_ns) + period_ns)) // (2 * period_ns))
        self._next_index = max(index + 1, first_far_enough)
        return Tick(index=index, due_ns=due_ns, woke_ns=now_ns, skipped=skipped)
