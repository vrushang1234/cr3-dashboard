"""The server's own process figures, sampled every 60 s into a fixed ring (M7 section 12.2).

A robot day's only channel is the diagnostics file; this is how it can show that the server's
memory, threads or handles grew during the day. Nothing here is published, shown on the page or
routed. The export writes the ring as ``server/process.json`` (``format_version`` 1).

What is read, and from where:

Every operating-system call lives in ``backend.core.platform_support`` (the one module that may
use ``ctypes``); this module asks it and records what comes back, ``None`` meaning no value.

* Linux: one read of ``/proc/self/status`` (``VmRSS``, ``VmHWM``, ``Threads``) and a listing of
  ``/proc/self/fd`` (open file descriptors).
* Windows, through ``ctypes`` against the system DLLs (nothing is installed):
  ``K32GetProcessMemoryInfo`` (working set, its peak, private bytes),
  ``GetProcessHandleCount`` (open handles) and ``CreateToolhelp32Snapshot`` with
  ``Thread32First`` and ``Thread32Next`` (the operating system's threads of this process).
* Everywhere: ``threading.active_count()`` (Python threads), ``gc.get_stats()`` (collections per
  generation) and ``gc.get_count()``, and the uptime from ``time.perf_counter_ns``.

A figure the platform cannot give is ``null``, never a guess: handles on Linux, descriptors on
Windows, private bytes on Linux, everything operating-system specific on a third platform. A
figure that fails to read is ``null`` too, with one warning in the log per figure for the life
of the process.

The thread (``cr3-procstat``) is never a control thread. It sleeps with ``time.sleep`` to an
absolute ``perf_counter`` deadline, in slices of at most ``SLICE_S`` so that it sees the stop
flag, and does no work in a slice where no sample is due. The ring is a list of 1,440
preallocated slots (24 h at 60 s) that is overwritten in place and never grows.
"""

from __future__ import annotations

import gc
import logging
import sys
import threading
import time
from datetime import UTC, datetime
from typing import Any, Final

from backend.core import platform_support

__all__ = [
    "CAPACITY",
    "FORMAT_VERSION",
    "INTERVAL_S",
    "ProcessSampler",
    "read_figures",
]

_log = logging.getLogger("cr3.procstat")

FORMAT_VERSION: Final = 1
INTERVAL_S: Final = 60.0
CAPACITY: Final = 1440  # 24 h of samples at INTERVAL_S
SLICE_S: Final = 0.25  # longest sleep: how soon the thread sees the stop flag

_WINDOWS: Final = sys.platform == "win32"
_LINUX: Final = sys.platform.startswith("linux")
_UTC_FORMAT: Final = "%Y-%m-%dT%H:%M:%SZ"

# Every operating-system figure, so that a failed read has a name and an absent one is null.
_OS_FIGURES: Final = (
    "rss_bytes",
    "peak_rss_bytes",
    "private_bytes",
    "threads",
    "open_handles",
    "open_fds",
)

_UNREADABLE: Final = "the platform gave no value (cause: debug log of cr3.platform)"

_warned: set[str] = set()
_warned_lock = threading.Lock()


def _warn_once(figure: str, error: object) -> None:
    with _warned_lock:
        if figure in _warned:
            return
        _warned.add(figure)
    _log.warning("process figure %s could not be read (recorded as null): %r", figure, error)


# ------------------------------------------------------------------- reading the platform


def _linux_figures() -> dict[str, int | None]:
    out: dict[str, int | None] = dict.fromkeys(_OS_FIGURES)
    status = platform_support.proc_status_figures()
    if status is None:
        status = (None, None, None)
    out["rss_bytes"], out["peak_rss_bytes"], out["threads"] = status
    for name in ("rss_bytes", "peak_rss_bytes", "threads"):
        if out[name] is None:
            _warn_once(name, _UNREADABLE)
    out["open_fds"] = platform_support.open_fd_count()
    if out["open_fds"] is None:
        _warn_once("open_fds", _UNREADABLE)
    return out


def _windows_figures() -> dict[str, int | None]:
    out: dict[str, int | None] = dict.fromkeys(_OS_FIGURES)
    memory = platform_support.windows_memory()
    if memory is not None:
        out["rss_bytes"], out["peak_rss_bytes"], out["private_bytes"] = memory
    else:
        for name in ("rss_bytes", "peak_rss_bytes", "private_bytes"):
            _warn_once(name, _UNREADABLE)
    out["open_handles"] = platform_support.windows_handle_count()
    if out["open_handles"] is None:
        _warn_once("open_handles", _UNREADABLE)
    out["threads"] = platform_support.windows_thread_count()
    if out["threads"] is None:
        _warn_once("threads", _UNREADABLE)
    return out


# ------------------------------------------------------------------------------- the figures


def read_figures() -> dict[str, int | None]:
    """The operating-system figures of this process: ``rss_bytes`` (resident memory: the working
    set on Windows), ``peak_rss_bytes``, ``private_bytes`` (Windows only), ``threads`` (the
    operating system's), ``open_handles`` (Windows) and ``open_fds`` (elsewhere). A figure that
    cannot be given is ``None``."""
    if _WINDOWS:
        return _windows_figures()
    if _LINUX:
        return _linux_figures()
    return dict.fromkeys(_OS_FIGURES)


class ProcessSampler:
    """The ring of samples and the thread that fills it."""

    def __init__(
        self,
        *,
        start_ns: int,
        capacity: int = CAPACITY,
        interval_s: float = INTERVAL_S,
    ) -> None:
        self._start_ns = start_ns
        self._interval_s = interval_s
        self._ring: list[dict[str, Any] | None] = [None] * capacity
        self._written = 0  # samples ever taken; the slot is `_written % capacity`
        self._lock = threading.Lock()

    @property
    def capacity(self) -> int:
        """The ring's length; it never changes."""
        return len(self._ring)

    def sample(self) -> dict[str, Any]:
        """Read every figure now and put one sample into the ring (and return it)."""
        began_ns = time.perf_counter_ns()
        cpu_began_ns = time.thread_time_ns()
        figures = read_figures()
        stats = gc.get_stats()
        sample: dict[str, Any] = {
            "t_utc": datetime.now(UTC).strftime(_UTC_FORMAT),
            "uptime_s": round((began_ns - self._start_ns) / 1e9, 3),
            **figures,
            "python_threads": threading.active_count(),
            "gc_collections": [int(row["collections"]) for row in stats],
            "gc_pending": list(gc.get_count()),
        }
        sample["sample_cpu_ms"] = round((time.thread_time_ns() - cpu_began_ns) / 1e6, 3)
        sample["sample_ms"] = round((time.perf_counter_ns() - began_ns) / 1e6, 3)
        with self._lock:
            self._ring[self._written % len(self._ring)] = sample
            self._written += 1
        return sample

    def samples(self) -> list[dict[str, Any]]:
        """The samples in the ring, oldest first (at most ``capacity``)."""
        with self._lock:
            size = len(self._ring)
            count = min(self._written, size)
            first = self._written - count
            rows = [self._ring[(first + i) % size] for i in range(count)]
        return [row for row in rows if row is not None]

    def document(self) -> dict[str, Any]:
        """``server/process.json``: the ring with its description. Takes one sample first if the
        ring is empty, so that an export always holds one."""
        if not self.samples():
            self.sample()
        return {
            "format_version": FORMAT_VERSION,
            "platform": sys.platform,
            "interval_s": self._interval_s,
            "capacity": self.capacity,
            "samples_taken": self._written,
            "figures": {
                "rss_bytes": "resident memory (Windows: the working set)",
                "peak_rss_bytes": "its peak",
                "private_bytes": "private memory (Windows only)",
                "threads": "the operating system's threads of the process",
                "python_threads": "threading.active_count()",
                "open_handles": "Windows only",
                "open_fds": "not Windows",
                "gc_collections": "collections so far, generations 0 to 2",
                "gc_pending": "the collector's counters now, generations 0 to 2",
                "sample_cpu_ms": "the CPU time taking the sample cost (the cost of the thread)",
                "sample_ms": "the wall time it took (includes waiting for the interpreter lock)",
            },
            "samples": self.samples(),
        }

    def run(self, stop: threading.Event) -> None:
        """The thread's body: a sample at once, then one every ``interval_s``, until ``stop``.

        Sleeps to an absolute ``perf_counter`` deadline in slices of at most ``SLICE_S``; between
        two samples a wake-up only looks at the clock and the flag. Never raises.
        """
        # One read that is not kept, so that the first kept sample does not carry the cold cost
        # of the first read of every file and system call (measured: 5 ms against 0.04 ms).
        try:
            read_figures()
            gc.get_stats()
            datetime.now(UTC).strftime(_UTC_FORMAT)
        except Exception:  # noqa: BLE001 - the same rule as for a sample
            _log.exception("process sampling failed")
        next_s = time.perf_counter()
        while not stop.is_set():
            now_s = time.perf_counter()
            if now_s >= next_s:
                try:
                    self.sample()
                except Exception:  # noqa: BLE001 - a failing sample must not end the thread
                    _log.exception("process sampling failed")
                now_s = time.perf_counter()
                next_s += self._interval_s
                if next_s <= now_s:
                    next_s = now_s + self._interval_s
            time.sleep(max(min(next_s - time.perf_counter(), SLICE_S), 0.0))
