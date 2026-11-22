"""Long work on a worker thread gives the interpreter back to the control threads (BOARD.md ruling
160(c), task T7.12c).

CPython runs Python code on one thread at a time. A thread that does nothing but Python work keeps
the interpreter until another thread has asked for it and waited the switch interval (5 ms) for
it. Every time a control thread wakes from its sleep, returns from a socket call or takes a lock
another thread held, it asks again, and one motion tick passes several such points: so while a
worker thread computed a diagnostics export (about 1.5 s of Python work on a full day's logs and
motion records), the motion threads' ``ServoJ`` intervals rose to 35 to 62 ms and the feedback
readers fell behind by three packets and more (a backlog event) many times a second. Measured in
T7.12c; the export's compression does not count, because ``zlib`` releases the interpreter.

``InterpreterPacer`` is called between the pieces of such work. Once the work has run for
``SLICE_NS`` since its last pause it sleeps ``PAUSE_S``, which releases the interpreter long
enough for every thread that is waiting for it to run. A thread that asks while the work runs
then waits at most about one slice instead of a switch interval.

Only a worker thread of the web layer uses it, never a control thread, and never while a lock is
held that another thread needs: pausing there would make that thread wait for the pause too.
"""

from __future__ import annotations

import time
from typing import Final

__all__ = ["PAUSE_S", "SLICE_NS", "InterpreterPacer"]

SLICE_NS: Final[int] = 1_000_000  # the longest run of work between two pauses
PAUSE_S: Final[float] = 0.0005  # how long a pause releases the interpreter


class InterpreterPacer:
    """Call it between the pieces of a long piece of Python work on a worker thread."""

    __slots__ = ("_since_ns", "_slice_ns", "pause_s", "pauses")

    def __init__(self, *, slice_ns: int = SLICE_NS, pause_s: float = PAUSE_S) -> None:
        self._slice_ns = slice_ns
        self.pause_s = pause_s
        self._since_ns = time.perf_counter_ns()
        self.pauses = 0  # how many pauses were made

    def __call__(self) -> None:
        """Pause if the work has run for a slice since the last pause; otherwise return at once."""
        if time.perf_counter_ns() - self._since_ns < self._slice_ns:
            return
        time.sleep(self.pause_s)
        self.pauses += 1
        self._since_ns = time.perf_counter_ns()
