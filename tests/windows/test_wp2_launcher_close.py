"""WP2 (`M7-hardening.md` 11.3): the launcher's window closed with the arm enabled.

`scripts/start.bat` runs the `start` tool, which restarts a server that ended in a crash after 2 s
(ruling 136(b)). Closing its window must end the server in order, disable the arm, and leave no
second server behind. Off Windows the launcher is `python -m backend.tools.start` and the end
request is SIGTERM; the measurement and the checks are the same.

Windows-only lines: running `scripts/start.bat` through `cmd` and the console message
(`benchutil.ServerBench.start_server` and `benchutil.console_event`). The test skips on Windows
when the checkout has no `.venv` (the batch file needs it) or the console window cannot be reached.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import httpx
import pytest

from tests.conftest import FakeRobotFactory
from tests.serverutil import BASE
from tests.windows.benchutil import REPO_ROOT, WINDOWS, ServerBench, Unsupported, fake_config
from tests.windows.probeutil import Probe

pytestmark = pytest.mark.serial  # b: measures a duration and reports it


def _answers(bench: ServerBench) -> bool:
    try:
        return httpx.get(f"{bench.base}{BASE}/health", timeout=2.0).status_code == 200
    except httpx.HTTPError:
        return False


def test_closing_the_launcher_leaves_no_second_server_and_a_disabled_arm(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory, probe: Probe
) -> None:
    if not WINDOWS and Path(sys.prefix).resolve() != (REPO_ROOT / ".venv").resolve():
        pytest.skip("the start tool runs only from this checkout's own .venv, which is not in use")
    if WINDOWS and not (REPO_ROOT / ".venv" / "Scripts" / "python.exe").exists():
        pytest.skip("Windows: scripts\\start.bat needs .venv, which this checkout does not have")
    bench = ServerBench(tmp_path, fake_robot_factory(fake_config()))
    try:
        bench.start_server(console="own" if WINDOWS else "plain", launcher=True)
        bench.set_scene("idle")
        try:
            ended = bench.end("close", wait_s=15.0)
        except Unsupported as exc:
            pytest.skip(f"Windows: {exc}; the manual form is the first item of the runbook")
        time.sleep(4.0)  # longer than the 2 s before a restart
        second = _answers(bench)
        snap = bench.fake.snapshot()
        probe.record("launcher_close_to_end_s", round(ended.seconds_s, 3))
        probe.record(
            "launcher_exit_code", "none (killed)" if ended.exit_code is None else ended.exit_code
        )
        probe.record("second_server_appeared", second)
        probe.record("arm_reads_disabled", not snap.enabled)
        assert not second, "a second server answers on the port 4 s after the launcher ended"
        assert not snap.enabled, "the arm was left enabled"
    finally:
        bench.cleanup()
