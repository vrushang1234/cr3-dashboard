"""The per-thread stall watcher: a soak DIAGNOSTIC (BOARD.md ruling 175(c)), not a criterion.

It reports the longest stall charged to each thread of the server during a run. It sets no limit
and fails nothing: no figure here is compared with anything, and there is no function that
returns a verdict. It is OFF by default, because it changes what is measured (measured at ruling
175(c): 2,075 context switches a second against about 1,400 with the older probe attached, and
8 of 60 self-tests beside an export failed against 0). Turn it on for a run with
``SOAK_STALLS=1`` (the report is written to ``stalls.json`` in the run's work folder, beside the
server's log) or ``SOAK_STALLS=<file>``; `tests/soak/exportprofile.py` reads it back and puts it
in the run's result. It works for any soak that starts the server with `ServerProcess`.

How it works. A thread INSIDE the server sleeps 2 ms at a time to absolute `perf_counter`
deadlines. A wake-up more than ``MIN_LATE_MS`` late is a stall of the whole process (or the
machine). It is charged to the thread whose own CPU clock advanced most since the last wake-up,
if that advance is at least half of the stall; otherwise it is "(not charged)": no thread of the
process was running, which is the operating system's scheduling or another process. The CPU clock
of each thread is read at every wake-up (Linux: `pthread_getcpuclockid`; not available on
Windows, where the report says so).

This module has no imports from the repository: the server's `sitecustomize` loads it by path
before anything else is imported.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

PERIOD_NS = 2_000_000
MIN_LATE_MS = 2.0
WRITE_EVERY_S = 1.0
NOT_CHARGED = "(not charged)"
WATCHER_NAME = "soak-stallwatch"


def _cpu_ns() -> dict[int, int]:
    """CPU time of every live thread, by thread id."""
    out: dict[int, int] = {}
    for thread in threading.enumerate():
        ident = thread.ident
        if ident is None:
            continue
        try:
            out[ident] = time.clock_gettime_ns(time.pthread_getcpuclockid(ident))
        except OSError, OverflowError, ValueError:
            continue
    return out


def _write(path: Path, doc: dict[str, Any]) -> None:
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    temp.replace(path)


def _watch(path: Path) -> None:
    supported = hasattr(time, "pthread_getcpuclockid") and hasattr(time, "clock_gettime_ns")
    threads: dict[str, dict[str, float]] = {}
    me = threading.get_ident()
    started = time.perf_counter_ns()
    wakes = 0
    due = started + PERIOD_NS
    previous = _cpu_ns() if supported else {}
    last_write = started
    while True:
        now = time.perf_counter_ns()
        if due > now:
            time.sleep((due - now) / 1e9)
        woke = time.perf_counter_ns()
        late_ms = (woke - due) / 1e6
        wakes += 1
        current = _cpu_ns() if supported else {}
        if late_ms >= MIN_LATE_MS:
            names = {t.ident: t.name for t in threading.enumerate()}
            used = [
                ((current[i] - previous.get(i, current[i])) / 1e6, i) for i in current if i != me
            ]
            used_ms, ident = max(used, default=(0.0, None))
            name = names.get(ident, str(ident)) if used_ms >= late_ms / 2 else NOT_CHARGED
            row = threads.setdefault(name, {"longest_ms": 0.0, "stalls": 0, "total_ms": 0.0})
            row["longest_ms"] = round(max(row["longest_ms"], late_ms), 2)
            row["stalls"] += 1
            row["total_ms"] = round(row["total_ms"] + late_ms, 2)
        previous = current
        due += PERIOD_NS
        if due < woke:
            due = woke + PERIOD_NS
        if woke - last_write >= WRITE_EVERY_S * 1e9:
            last_write = woke
            _write(
                path,
                {
                    "supported": supported,
                    "period_ms": PERIOD_NS / 1e6,
                    "min_late_ms": MIN_LATE_MS,
                    "wakes": wakes,
                    "span_s": round((woke - started) / 1e9, 1),
                    "threads": threads,
                },
            )


def start(path: str | Path) -> threading.Thread:
    """Start the watcher in this process; it writes its report to ``path`` every second."""
    thread = threading.Thread(target=_watch, args=(Path(path),), name=WATCHER_NAME, daemon=True)
    thread.start()
    return thread


def read_report(path: Path) -> dict[str, Any] | None:
    """The report the watcher last wrote, or None (never started, or no write yet)."""
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    return doc if isinstance(doc, dict) else None


def format_report(doc: dict[str, Any] | None) -> list[str]:
    """The report as lines, the longest stall first. It states figures and judges none of them."""
    if doc is None:
        return ["thread stalls: no report was written"]
    if not doc.get("supported"):
        return ["thread stalls: not available on this system (no per-thread CPU clock)"]
    lines = [
        (
            f"thread stalls (diagnostic, no limit; wake-ups more than {doc['min_late_ms']} ms "
            f"late, {doc['wakes']} wake-ups in {doc['span_s']} s):"
        )
    ]
    rows = sorted(doc["threads"].items(), key=lambda item: -item[1]["longest_ms"])
    lines += [
        f"  {name:32s} longest {row['longest_ms']:7.1f} ms  stalls {int(row['stalls']):5d}  "
        f"total {row['total_ms']:8.1f} ms"
        for name, row in rows
    ]
    if not rows:
        lines.append("  none")
    return lines
