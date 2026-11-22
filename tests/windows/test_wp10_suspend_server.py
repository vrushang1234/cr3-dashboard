"""WP10 (`M7-hardening.md` 11.3): `suspend_server` (`tools.md` 10; rulings 106, 115(a), 116(a)).

The real tool freezes a real server, which has an arm jogging on a fake robot, for 2 s. Three runs:
(a) left alone; (b) Ctrl+C while frozen; (c) a second Ctrl+C right after the first, during the
release. Recorded: the lines the tool printed (`FROZEN`, `RUNNING AGAIN`), its exit code, the fake
robot's longest gap between `ServoJ` arrivals, and whether the server answers afterwards. The server
must always run again; the lines are `tools.md` 10's.

On Linux the freeze is `SIGSTOP` and the interrupts are `SIGINT` to the tool; on Windows the freeze
is `NtSuspendProcess` and the interrupts are console events sent to the tool's own console.
Windows-only lines: the console flag in `_start_tool` and `console_event` (in `benchutil`).
"""

from __future__ import annotations

import itertools
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest

from tests.conftest import FakeRobotFactory
from tests.serverutil import BASE
from tests.support import wait_until
from tests.windows.benchutil import (
    REPO_ROOT,
    WINDOWS,
    ServerBench,
    console_event,
    fake_config,
)
from tests.windows.probeutil import Probe

pytestmark = pytest.mark.serial  # d: suspends a process and signals another

FREEZE_S = 2.0


@pytest.fixture
def bench(tmp_path: Path, fake_robot_factory: FakeRobotFactory) -> Iterator[ServerBench]:
    made = ServerBench(tmp_path, fake_robot_factory(fake_config()))
    yield made
    made.cleanup()


def _start_tool(bench: ServerBench, out: Path) -> subprocess.Popen[bytes]:
    command = [
        sys.executable, "-m", "backend.tools.suspend_server",
        "--after", "0.5", "--for", str(FREEZE_S), "--config", str(bench.config),
    ]  # fmt: skip
    options: dict[str, object] = {}
    if WINDOWS:  # Windows only
        options["creationflags"] = subprocess.CREATE_NEW_CONSOLE
    else:
        options["start_new_session"] = True
    with out.open("wb") as handle:
        return subprocess.Popen(
            command,
            cwd=REPO_ROOT,
            stdout=handle,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            **options,  # type: ignore[arg-type]
        )


def _interrupt(tool: subprocess.Popen[bytes]) -> None:
    if WINDOWS:  # Windows only
        console_event(tool.pid, "ctrl_c")
    else:
        import signal  # noqa: PLC0415

        tool.send_signal(signal.SIGINT)


def _longest_servoj_gap_s(bench: ServerBench, until_ns: int) -> float:
    """The longest silence between `ServoJ` arrivals, the one that runs to `until_ns` included
    (after the release the server may send none: the stalled motion latches Stop instead)."""
    times = [r.time_ns for r in bench.fake.received() if r.name == "servoj"]
    if not times:
        return 0.0
    gaps = [(b - a) / 1e9 for a, b in itertools.pairwise(times)]
    return max([*gaps, (until_ns - times[-1]) / 1e9])


def _answers(bench: ServerBench) -> bool:
    try:
        return httpx.get(f"{bench.base}{BASE}/health", timeout=3.0).status_code == 200
    except httpx.HTTPError:
        return False


@pytest.mark.parametrize("case", ["alone", "ctrl_c_while_frozen", "second_ctrl_c_in_the_release"])
def test_the_server_always_runs_again(
    case: str,
    bench: ServerBench,
    tmp_path: Path,
    probe: Probe,
    report_attachments: Callable[[str, Callable[[], str]], None],
) -> None:
    bench.start_server()
    bench.set_scene("jog")
    out = tmp_path / "suspend.out"
    report_attachments(
        "suspend_server output", lambda: out.read_text(encoding="utf-8", errors="replace")
    )
    tool = _start_tool(bench, out)
    try:
        if case != "alone":
            wait_until(
                lambda: "FROZEN" in out.read_text(encoding="utf-8", errors="replace"),
                10.0,
                "the tool to freeze the server",
            )
            time.sleep(0.5)
            _interrupt(tool)
            if case == "second_ctrl_c_in_the_release":
                time.sleep(0.05)
                _interrupt(tool)
        code = tool.wait(timeout=30.0)
        ended_ns = time.perf_counter_ns()
    finally:
        if tool.poll() is None:
            tool.kill()
            tool.wait(timeout=10)
    text = out.read_text(encoding="utf-8", errors="replace")
    time.sleep(1.0)
    again = _answers(bench)
    probe.record(f"{case}_exit_code", code)
    probe.record(
        f"{case}_lines",
        " | ".join(line.strip() for line in text.splitlines() if line.strip())[:300],
    )
    probe.record(f"{case}_longest_servoj_gap_s", round(_longest_servoj_gap_s(bench, ended_ns), 3))
    probe.record(f"{case}_server_runs_again", again)
    assert again, "the server does not answer after the tool ended"
    assert "FROZEN" in text, text
    assert "RUNNING AGAIN" in text, text
    assert "Traceback" not in text
    assert code == (0 if case == "alone" else 130), (code, text)
    if case == "alone":
        assert _longest_servoj_gap_s(bench, ended_ns) >= FREEZE_S * 0.8
