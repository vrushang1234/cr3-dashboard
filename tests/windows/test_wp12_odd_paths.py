"""WP12 (`M7-hardening.md` 11.3): a folder whose path has a blank and a character outside ASCII, and
a data directory under a path 200 characters long.

In such a folder (configuration, data directory, user-interface build, lock file and the server's
console output all live below it): the server starts (without `--sim`, on a fake robot), one
recording is made, one diagnostics file is exported, one point is saved, and `doctor` is run.
Recorded: each step's result and the names of the files written. All must succeed. Runs on Linux
too.

Not covered: the CHECKOUT itself under such a path (a test cannot move the checkout; the bench
run's machine section records whether the owner's checkout path has a blank or a non-ASCII
character, and its length). The row's `setup --check` does not exist: `setup` has no such option
(`backend/tools/setup.py`), and running `setup` itself would install packages. Reported as a gap.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.conftest import FakeRobotFactory
from tests.windows.benchutil import REPO_ROOT, ServerBench, fake_config
from tests.windows.probeutil import Probe

pytestmark = pytest.mark.serial  # b: starts a real server and reports what it wrote

CASES = {
    "blank_and_non_ascii": "dätä dir é",
    "path_over_200_characters": "/".join(["a" * 40] * 5),
}


@pytest.fixture
def bench_in(tmp_path: Path, fake_robot_factory: FakeRobotFactory) -> Iterator[object]:
    made: list[ServerBench] = []

    def make(folder: str) -> ServerBench:
        root = tmp_path / folder
        root.mkdir(parents=True)
        bench = ServerBench(root, fake_robot_factory(fake_config()))
        made.append(bench)
        return bench

    yield make
    for bench in made:
        bench.cleanup()


def _files(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


@pytest.mark.parametrize("case", sorted(CASES))
def test_every_step_works_in_such_a_folder(case: str, bench_in: object, probe: Probe) -> None:
    bench: ServerBench = bench_in(CASES[case])  # type: ignore[operator]
    before: list[str] = []
    bench.start_server()
    probe.record(f"{case}_path_length_count", len(str(bench.data_dir)))
    probe.record(f"{case}_start_ok", True)
    bench.hold_control()
    before = _files(bench.data_dir)

    started = bench.rest("POST", "/robots/r0/recordings", json={"label": "wp12"})
    time.sleep(1.0)
    stopped = bench.rest("POST", "/robots/r0/recordings/stop")
    diagnostics = bench.rest("POST", "/diagnostics", json={"note": "wp12"})
    point = bench.rest("POST", "/robots/r0/points", json={"name": "café wp12"})
    codes = {
        "recording_start": started.status_code,
        "recording_stop": stopped.status_code,
        "diagnostics": diagnostics.status_code,
        "point": point.status_code,
    }
    for step, status in codes.items():
        probe.record(f"{case}_{step}_status", status)
    written = [n for n in _files(bench.data_dir) if n not in before]
    probe.record(f"{case}_files_written", ascii([n for n in written if not n.startswith("logs/")]))

    done = subprocess.run(
        [sys.executable, "-m", "backend.tools.doctor", "--config", str(bench.config), "--no-robot"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        timeout=60,
        check=False,
    )
    probe.record(f"{case}_doctor_exit_code", done.returncode)
    assert codes == {
        "recording_start": 201,
        "recording_stop": 200,
        "diagnostics": 201,
        "point": 201,
    }, (codes, started.text[:200], point.text[:200])
    assert "Traceback" not in done.stdout + done.stderr
    # D01 (the interpreter is not the checkout's .venv: the tests run from another one) and D05
    # (no UI build) describe the test environment, not the path; any other failure is the path's.
    failed = set(re.findall(r"\[FAIL\] (D\d\d)", done.stdout))
    probe.record(f"{case}_doctor_failed_checks", ",".join(sorted(failed)) or "none")
    assert failed <= {"D01", "D05"}, done.stdout
