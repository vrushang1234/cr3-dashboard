"""WP5 (`M7-hardening.md` 11.3): the timing self-test's twelve figures on this PC.

The row asks for the run under a real browser on this PC's GPU, with Plots and the 3D view visible.
A Python test cannot drive that page (the browser suites are `tests/e2e`, not this package), so
this probe runs the self-test through the API with the server in this process, no page open, and
records all twelve figures of `core.md` 13.3 and the verdict. Without a page the conditions "a
control connection whose page reported its plots and 3D view visible" and "a telemetry client" are
not met, so the verdict is at best `incomplete`: the probe judges the figures only (no check
outside its limit), not the verdict. The GPU part of the row is not covered.

Run length: 60 s on Windows, the 10 s minimum elsewhere. The limits are asserted on Windows only
(on a busy Linux machine they would fail for reasons that are not Windows').
"""

from __future__ import annotations

import time

import pytest

from tests.conftest import ServerFactory
from tests.serverutil import BASE
from tests.windows.probeutil import WINDOWS, Probe

pytestmark = pytest.mark.serial  # b: measures a duration and reports it

DURATION_S = 60 if WINDOWS else 10
TWELVE = {
    "tick_late_fraction",
    "tick_interval_max_ms",
    "ticks_skipped",
    "ticks_not_fresh",
    "publish_gap_max_ms",
    "feedback_lag_p99_ms",
    "backlog_events",
    "event_loop_delay_max_ms",
    "ping_interval_max_ms",
    "ping_age_max_ms",
    "recording_dropped_rows",
    "gc_pause_max_ms",
}


def test_the_selftest_figures_without_a_page(server_factory: ServerFactory, probe: Probe) -> None:
    rig = server_factory(robots=1)
    # a real socket: the run's driver task lives on the server's own event loop
    # closed here: left open, its connection was found unclosed at the end of the serial pass
    with rig.http_client() as client:
        started = client.post(f"{BASE}/selftest", json={"duration_s": DURATION_S})
        assert started.status_code == 202, started.text
        deadline = time.perf_counter() + DURATION_S + 40
        latest = None
        while time.perf_counter() < deadline:
            status = client.get(f"{BASE}/selftest").json()
            if not status["running"] and status["latest"] is not None:
                latest = status["latest"]
                break
            time.sleep(0.5)
    assert latest is not None, "the self-test did not finish"
    checks = {c["name"]: c for c in latest["checks"]}
    for name, check in checks.items():
        probe.record(
            f"selftest_{name}", "not measured" if check["value"] is None else check["value"]
        )
    probe.record("selftest_verdict", latest["verdict"])
    unmet = [c["name"] for c in latest["conditions"] if not c["met"]]
    probe.record("selftest_unmet_conditions", ", ".join(unmet) or "none")
    assert set(checks) >= TWELVE, f"missing figures: {sorted(TWELVE - set(checks))}"
    if WINDOWS:  # Windows only
        outside = [n for n, c in checks.items() if c["passed"] is False]
        assert not outside, f"outside their limits: {outside}"
