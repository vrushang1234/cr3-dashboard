"""Hold every Python thread of the test process for a chosen time (a delayed server).

`list.sort` on a list of integers is one C call that never releases the interpreter lock, so
while it runs no other thread of this process (the feedback reader, the dashboard worker, the
supervisor) is scheduled. Fake robots in other processes keep running and keep sending. The
size of the list is calibrated on this machine, and every hold measures that it really blocked
a sleeping probe thread for about the intended time. It needs no signals, so it runs on
Windows and Linux alike.
"""

from __future__ import annotations

import random
import sys
import threading
import time
from dataclasses import dataclass

import pytest

_CALIBRATION_N = 400_000
_calibrated: dict[str, float] = {}


@dataclass(frozen=True)
class Hold:
    """One hold: its start and end (`time.perf_counter_ns`) and how long the probe was blocked."""

    start_ns: int
    end_ns: int
    blocked_s: float

    @property
    def held_s(self) -> float:
        return (self.end_ns - self.start_ns) / 1e9


def _shuffled(n: int) -> list[int]:
    data = list(range(n))
    random.Random(12345).shuffle(data)
    return data


def _sort_time_s(n: int) -> float:
    data = _shuffled(n)
    started = time.perf_counter()
    data.sort()
    return time.perf_counter() - started


def prepare(hold_s: float) -> list[int]:
    """A shuffled list whose sort takes about `hold_s` seconds on this machine (calibrated)."""
    if hasattr(sys, "_is_gil_enabled") and not sys._is_gil_enabled():
        pytest.skip("a free-threaded interpreter has no interpreter lock to hold")
    key = f"n{hold_s}"
    if key not in _calibrated:
        _sort_time_s(50_000)  # warm up
        n = _CALIBRATION_N
        for _ in range(4):  # sort time is not linear in n: close in on the target
            took_s = min(_sort_time_s(n) for _ in range(2))
            n = max(10_000, int(n * hold_s / took_s))
        _calibrated[key] = float(n)
    return _shuffled(int(_calibrated[key]))


def hold_all_threads(data: list[int]) -> Hold:
    """Sort `data` (a copy) in this thread; asserts that a probe thread was blocked meanwhile."""
    work = data.copy()
    gaps: list[float] = []
    stop = threading.Event()
    running = threading.Event()

    def probe() -> None:
        last = time.perf_counter()
        running.set()
        while not stop.is_set():
            time.sleep(0.001)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    thread = threading.Thread(target=probe, name="hold-probe", daemon=True)
    thread.start()
    running.wait(2.0)
    time.sleep(0.02)
    start_ns = time.perf_counter_ns()
    work.sort()
    end_ns = time.perf_counter_ns()
    time.sleep(0.02)
    stop.set()
    thread.join(2.0)
    hold = Hold(start_ns, end_ns, max(gaps))
    assert hold.blocked_s >= 0.8 * hold.held_s, f"the sort did not block other threads: {hold}"
    return hold
