"""Ruling 150(d), tested through the core (T7.16b): the two periodic threads of a recording.

The recording figures' refresh (`cr3-recinfo-<id>`, `core.md` 1 and 10) and the recorder's writer
(`cr3-rec-<id>` in the table of `core.md` 1) were changed from timed waits to sleeps to an absolute
`perf_counter` deadline in slices that see the stop flag. What must still hold:

1. the figures of the active recording in the snapshot (rows written so far, size on disk)
   advance every 0.25 s, not faster, not much slower;
2. the writer still drains: rows offered reach the file while the recording runs;
3. stopping the core while a recording runs ends both threads within the bound the specification
   gives for a stop (`RobotCore.stop` "returns within `timeout_s`", 3.0 s), and the recording is
   closed with its rows on disk.
"""

from __future__ import annotations

import csv
import itertools
import statistics
import threading
import time
from pathlib import Path

import pytest

from backend.core.recording import RecordingInfo
from tests.conftest import CoreFactory
from tests.support import wait_until

pytestmark = pytest.mark.serial  # a: asserts a refresh period and a stop bound in seconds

STOP_BOUND_S = 3.0


def _threads(prefix: str) -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith(prefix)]


def _recorder_threads(robot_id: str) -> list[threading.Thread]:
    """The writer thread: `cr3-rec-<id>` in the specification's table (core.md 1)."""
    return [
        t
        for t in threading.enumerate()
        if t.name in (f"cr3-rec-{robot_id}", f"cr3-recorder-{robot_id}")
    ]


def _rows_on_disk(info: RecordingInfo) -> int:
    with Path(info.path).open(encoding="utf-8", newline="") as handle:
        return max(len(list(csv.reader(handle))) - 1, 0)


def test_the_figures_of_the_active_recording_advance_every_quarter_second(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory()
    wait_until(lambda: rig.core.snapshot().health.packets_total > 20, 5.0, "feedback")
    rig.core.recorder().start()
    changes_s: list[float] = []
    last: tuple[int | None, int] | None = None
    deadline_s = time.perf_counter() + 4.6
    while time.perf_counter() < deadline_s:
        info = rig.core.snapshot().recording
        if info is not None:
            now = (info.rows, info.size_bytes)
            if now != last:
                changes_s.append(time.perf_counter())
                last = now
        time.sleep(0.004)
    gaps_s = [b - a for a, b in itertools.pairwise(changes_s)]
    # the first change is the figures of the recording's start; each later one is a refresh
    assert len(gaps_s) >= 12, f"the figures changed only {len(changes_s)} times in 4.6 s"
    median_s = statistics.median(gaps_s)
    assert 0.2 <= median_s <= 0.3, f"median refresh gap {median_s:.3f} s: {gaps_s}"
    assert max(gaps_s) < 0.6, f"a refresh missed: {gaps_s}"


def test_the_writer_drains_while_the_recording_runs(core_factory: CoreFactory) -> None:
    rig = core_factory()
    wait_until(lambda: rig.core.snapshot().health.packets_total > 20, 5.0, "feedback")
    info = rig.core.recorder().start()
    # The file is flushed at least once a second (core.md 10); rows must be on disk long before
    # the recording is stopped.
    wait_until(lambda: _rows_on_disk(info) > 50, 4.0, "rows reached the file while recording")
    assert _recorder_threads(rig.config.robots[0].id), "no writer thread while recording"
    final = rig.core.recorder().stop()
    assert (final.status, final.stop_reason, final.dropped_rows) == ("complete", "operator", 0)
    assert final.rows == _rows_on_disk(final)
    assert not _recorder_threads(rig.config.robots[0].id)


def test_stopping_the_core_during_a_recording_ends_both_threads_within_the_bound(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory()
    robot_id = rig.config.robots[0].id
    wait_until(lambda: rig.core.snapshot().health.packets_total > 20, 5.0, "feedback")
    info = rig.core.recorder().start()
    wait_until(lambda: _rows_on_disk(info) > 20, 4.0, "rows reached the file")
    figures = _threads(f"cr3-recinfo-{robot_id}")
    writers = _recorder_threads(robot_id)
    assert len(figures) == 1, [t.name for t in threading.enumerate()]
    assert len(writers) == 1, [t.name for t in threading.enumerate()]
    started_s = time.perf_counter()
    rig.core.stop()
    returned_s = time.perf_counter() - started_s
    for thread in (*figures, *writers):
        thread.join(max(STOP_BOUND_S - (time.perf_counter() - started_s), 0.0))
    ended_s = time.perf_counter() - started_s
    print(f"core.stop() returned after {returned_s:.3f} s; both threads gone after {ended_s:.3f} s")
    assert returned_s < STOP_BOUND_S
    assert not figures[0].is_alive(), "the figures thread is still alive"
    assert not writers[0].is_alive(), "the writer thread is still alive"
    assert ended_s < STOP_BOUND_S
    assert not rig.core.recorder().active(), "the recording was left open"
    closed = next(i for i in rig.core.recorder().list() if i.name == info.name)
    assert (closed.status, closed.stop_reason) == ("complete", "shutdown")
    assert closed.rows is not None
    assert closed.rows > 20
    assert closed.rows == _rows_on_disk(closed)
