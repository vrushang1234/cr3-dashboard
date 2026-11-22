"""WP4 (`M7-hardening.md` 11.3): timer rounding.

A timed wait rounds to about 15 ms on Windows; a sleep to an absolute `perf_counter` deadline does
not. Three measurements, each for `DURATION_S` (60 s on Windows, 3 s elsewhere, where the figures
are recorded and only sanity is asserted):

1. the periodic ticker alone (30 ms): intervals, and the share that woke more than 5 ms late;
2. the motion loop jogging a fake robot: the intervals between its `ServoJ` arrivals (the loop's
   own gaps between jogs, over 100 ms, are counted and left out);
3. the reserved Stop worker's reconnect: the reserved connection is dropped and the time until a
   new one is accepted is measured (ruling 142(b) measured 0.2195 s and 0.2003 s on Linux).

The limits (`core.md` 13.3: late share at most 0.001, largest at most 45 ms; the reconnect within
0.03 s of the Linux figure) are asserted on Windows only. Windows-only lines: the limit asserts.

Not measured: the supervisor cycle's intervals. They are not observable from outside the core (no
published record, no command on the wire), and reaching inside is allowed only by rulings 112(d)
and 139. Reported as a gap in the task file's row.
"""

from __future__ import annotations

import itertools
import time

import pytest

from backend.control.ticker import PeriodicTicker
from tests.conftest import CoreFactory
from tests.motionrig import enabled_rig, reserved_stop_rig
from tests.windows.probeutil import WINDOWS, Probe

pytestmark = pytest.mark.serial  # b: measures a duration and reports it

DURATION_S = 60.0 if WINDOWS else 3.0
LATE_SHARE_MAX = 0.001
INTERVAL_MAX_MS = 45.0
LINUX_RECONNECT_S = (0.2195, 0.2003)


def _late_share(intervals_ms: list[float], period_ms: float) -> float:
    return sum(1 for v in intervals_ms if v - period_ms > 5.0) / len(intervals_ms)


def test_the_ticker_alone_keeps_its_period(probe: Probe) -> None:
    ticker = PeriodicTicker(0.030)
    ticker.start()
    woke: list[int] = []
    end = time.perf_counter() + DURATION_S
    while time.perf_counter() < end:
        woke.append(ticker.wait_next().woke_ns)
    intervals_ms = [(b - a) / 1e6 for a, b in itertools.pairwise(woke)]
    probe.record_intervals_ms("ticker_interval", intervals_ms, 5.0)
    assert len(intervals_ms) > 0.8 * DURATION_S / 0.030
    if WINDOWS:  # Windows only
        assert _late_share(intervals_ms, 30.0) <= LATE_SHARE_MAX
        assert max(intervals_ms) <= INTERVAL_MAX_MS


def test_the_motion_loop_keeps_its_period_while_jogging(
    core_factory: CoreFactory, probe: Probe
) -> None:
    rig = enabled_rig(core_factory)
    start_ns = time.perf_counter_ns()
    end = time.perf_counter() + DURATION_S
    direction = 1
    while time.perf_counter() < end:
        motion_id, result = rig.jog(2, direction)
        assert result.accepted, result
        time.sleep(min(1.0, max(0.0, end - time.perf_counter())))
        rig.release(motion_id)
        rig.stop_heartbeats()
        rig.wait_motion_end(motion_id)
        direction = -direction
    arrivals = [r.time_ns for r in rig.servojs(start_ns)]
    gaps_ms = [(b - a) / 1e6 for a, b in itertools.pairwise(arrivals)]
    within = [g for g in gaps_ms if g <= 100.0]
    probe.record("servoj_count", len(arrivals))
    probe.record("servoj_gaps_over_100_ms_count", len(gaps_ms) - len(within))
    assert len(within) > 20, "the loop sent hardly any ServoJ"
    probe.record_intervals_ms("servoj_interval", within, 5.0)
    if WINDOWS:  # Windows only
        assert _late_share(within, 30.0) <= LATE_SHARE_MAX
        assert max(within) <= INTERVAL_MAX_MS


def test_the_reserved_stop_worker_reconnects_as_it_does_on_linux(
    core_factory: CoreFactory, probe: Probe
) -> None:
    rig, conn = reserved_stop_rig(core_factory)
    before = rig.fake.snapshot().connections_total["dashboard"]
    begin = time.perf_counter()
    rig.fake.drop_connection("dashboard", conn)
    while rig.fake.snapshot().connections_total["dashboard"] <= before:
        assert time.perf_counter() - begin < 5.0, "the reserved connection did not come back"
        time.sleep(0.001)
    seconds = time.perf_counter() - begin
    probe.record("reserved_reconnect_s", round(seconds, 4))
    assert 0.05 < seconds < 1.5  # sanity everywhere
    if WINDOWS:  # Windows only
        assert min(abs(seconds - figure) for figure in LINUX_RECONNECT_S) <= 0.03
