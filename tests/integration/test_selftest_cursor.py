"""The self-test judges only its own publications (BOARD.md ruling 174, cause 3; `core.md` 13).

The self-test's `publish_gap_max_ms` is the longest time between two publications of the plot
samples that it saw. Its cursor used to start at the OLDEST 500 plot samples, up to ten seconds
before the run, so a pause of the feedback, or an export, just before a self-test was counted as a
gap of the self-test's own. A real server (child process, `--sim`, one fake robot) shows it with a
pause the fake robot makes on purpose: with `feedback_pause_s` at 0.08 before the run starts, the
packets are held for 80 ms and then sent at once, so the plot ring holds a gap of about 80 ms when
the self-test begins. The run must not report it. A self-test started right after an export must
pass its checks.

Proven by breaking the product: the cursor starting at the oldest samples again, that is
`_Probe.start_plot_cursor` in `backend/core/selftest.py` leaving the cursor at 0 (catalogue B205):
the pause's 80 ms is then the self-test's `publish_gap_max_ms`.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.exportrig import stub_ui
from tests.soak.session import Client, TelemetryClient
from tests.soakutil import ServerProcess, Sim

PAUSE_S = 0.08
GAP_LIMIT_MS = 50.0  # the self-test's own limit (core.md 13.3)


class _Scene:
    def __init__(self, folder: Path) -> None:
        self.server = ServerProcess(folder, ui_dir=stub_ui(folder / "ui"), robots=("cr3",))
        self.server.start()
        self.client = Client(self.server, "cursor")
        self.client.until(lambda: self.client.holds("cr3"), 5.0, "the lock")
        self.plots = TelemetryClient(self.server)
        self.client.report_selftest = True
        self.sim = Sim(self.server)
        time.sleep(2.0)  # the feedback rate reads its full value after a second

    def selftest_checks(self, duration_s: float = 10.0) -> dict[str, dict[str, Any]]:
        http = self.client.http
        started = http.post("/selftest", json={"duration_s": duration_s})
        assert started.status_code in (200, 201, 202), started.text
        deadline = time.perf_counter() + duration_s + 20.0
        body: dict[str, Any] = {}
        while time.perf_counter() < deadline:
            body = http.get("/selftest").json()
            if not body["running"]:
                break
            time.sleep(0.25)
        assert not body["running"], "the self-test did not end"
        return {c["name"]: c for c in body["latest"]["checks"]}

    def close(self) -> None:
        self.client.close()
        self.plots.close()
        self.sim.close()
        self.server.stop()


@pytest.fixture(scope="module")
def scene(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Scene]:
    made = _Scene(tmp_path_factory.mktemp("cursor"))
    yield made
    made.close()


@pytest.mark.serial  # a: a bound in milliseconds on the self-test's publication gap
@pytest.mark.timeout(120)
def test_a_pause_before_the_self_test_is_not_its_publication_gap(scene: _Scene) -> None:
    scene.sim.call("cr3", "set_fault", name="feedback_pause_s", value=PAUSE_S)
    time.sleep(0.5)  # the pause is over and its gap is in the plot ring, 0.5 s old
    checks = scene.selftest_checks()
    gap = checks["publish_gap_max_ms"]["value"]
    assert gap is not None, "no publish gap measured"
    assert gap <= GAP_LIMIT_MS, f"publish_gap_max_ms {gap}"


@pytest.mark.serial  # a: a bound in milliseconds on the self-test's publication gap
@pytest.mark.timeout(120)
def test_a_self_test_right_after_an_export_passes(scene: _Scene) -> None:
    exported = scene.client.http.post("/diagnostics", json={"note": "cursor"})
    assert exported.status_code == 201, exported.text
    checks = scene.selftest_checks()
    failed = {n: (c["value"], c["limit"]) for n, c in checks.items() if c["passed"] is False}
    assert not failed, failed
    gap = checks["publish_gap_max_ms"]["value"]
    assert gap is not None, "no publish gap measured"
    assert gap <= GAP_LIMIT_MS, f"publish_gap_max_ms {gap}"
