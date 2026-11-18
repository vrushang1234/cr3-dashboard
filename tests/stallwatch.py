"""A record of the moments this test process stood still, attached to every failing test.

Many tests run a fake robot, a core and a motion loop as threads of the pytest process and expect
them to keep real time: feedback every 8 ms, a motion command every 30 ms. Anything that stops the
whole process for tens of milliseconds (a full garbage collection, a long call that keeps the
interpreter lock, the machine being busy) looks to the product like a robot that went silent, and
it rightly reports a fault. Such a failure cannot be told from a real defect by its message alone.

So the process watches itself: a thread sleeps 5 ms at a time and notes every time it woke more
than 40 ms late, and a collector callback notes every collection longer than 20 ms. When a test
fails, what was noted during that test is added to its report (`tests/conftest.py`). A failure
with a stall beside it is the environment; a failure with "none" is not, and must be investigated.
"""

from __future__ import annotations

import gc
import threading
import time
from collections import deque
from typing import Any, Final

STALL_MS: Final = 40.0
GC_PAUSE_MS: Final = 20.0
_SLEEP_S: Final = 0.005

# (perf_counter_ns at the end of the event, duration in ms, what)
_events: deque[tuple[int, float, str]] = deque(maxlen=2000)
# the watch's own state: when the running collection began, and whether the watch has started
_state: Final[dict[str, int]] = {"gc_start_ns": 0, "started": 0}


def _on_gc(phase: str, info: dict[str, Any]) -> None:
    if phase == "start":
        _state["gc_start_ns"] = time.perf_counter_ns()
        return
    now_ns = time.perf_counter_ns()
    pause_ms = (now_ns - _state["gc_start_ns"]) / 1e6
    if pause_ms > GC_PAUSE_MS:
        _events.append((now_ns, pause_ms, f"garbage collection, generation {info['generation']}"))


def _watch() -> None:
    last_ns = time.perf_counter_ns()
    while True:
        time.sleep(_SLEEP_S)
        now_ns = time.perf_counter_ns()
        late_ms = (now_ns - last_ns) / 1e6 - _SLEEP_S * 1e3
        if late_ms > STALL_MS:
            _events.append((now_ns, late_ms, "every thread of the process stood still"))
        last_ns = now_ns


def start() -> None:
    """Start watching (once per process)."""
    if _state["started"]:
        return
    _state["started"] = 1
    gc.callbacks.append(_on_gc)
    threading.Thread(target=_watch, name="test-stall-watch", daemon=True).start()


def report_since(start_ns: int) -> str:
    """What was noted since `start_ns`, one line per event, or a line saying there was nothing."""
    lines = [
        f"+{(end_ns - start_ns) / 1e9:7.3f} s  {duration_ms:6.1f} ms  {what}"
        for end_ns, duration_ms, what in list(_events)
        if end_ns >= start_ns
    ]
    if not lines:
        return (
            f"none: no stall over {STALL_MS:.0f} ms and no collection over {GC_PAUSE_MS:.0f} ms. "
            "This failure is not explained by the test process standing still."
        )
    return "\n".join(lines)
