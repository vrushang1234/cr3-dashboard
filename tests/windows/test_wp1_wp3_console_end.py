"""WP1 and WP3 (`M7-hardening.md` 11.3): the server ended through its console, in five scenes.

WP1: the console window closed. WP3: Ctrl+C and Ctrl+Break. Windows ends a process about 5 s after
its window is closed; the shutdown has 4.0 s and the handler blocks at most 4.5 s (`session.md`
10.1, 10.2). The same test runs on Linux with the end requests SIGTERM (for "close") and SIGINT
(for "ctrl_c"), which records the Linux figures and exercises every scene and measurement.

Per scene it records: seconds from the request to the end of the process, the exit code, whether
the log's last line is the end of the shutdown sequence, when `DisableRobot()` reached the fake
robot (seconds after the request), whether the arm reads disabled, and the `ModbusClose` count.

Windows-only lines: the console flags in `benchutil.ServerBench.start_server` and
`benchutil.console_event` (not exercised until the bench run). Ctrl+Break on Linux does not exist:
that case is skipped there.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests.conftest import FakeRobotFactory
from tests.windows.benchutil import SCENES, WINDOWS, ServerBench, Unsupported, fake_config
from tests.windows.probeutil import Probe

pytestmark = pytest.mark.serial  # b: measures a duration and reports it

# The log's last line when the sequence ran to its end: step 6 turns the robot's state to
# disconnected. ("shutdown finished in ..." is logged after the log writer has been stopped, so it
# never reaches the file: a finding, reported with the probe.)
LAST_STEP = "disconnected (shutdown)"
EXIT_LIMIT_S = 4.5  # the handler's limit (session.md 10.2)
HOW = [
    "close",
    "ctrl_c",
    pytest.param(
        "ctrl_break",
        marks=pytest.mark.skipif(
            not WINDOWS, reason="Windows only: Ctrl+Break does not exist on this system"
        ),
    ),
]


@pytest.fixture
def bench_factory(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory
) -> Iterator[Callable[..., ServerBench]]:
    made: list[ServerBench] = []

    def make(gripper: bool = False) -> ServerBench:
        bench = ServerBench(tmp_path, fake_robot_factory(fake_config()), gripper=gripper)
        made.append(bench)
        return bench

    yield make
    for bench in made:
        bench.cleanup()


@pytest.mark.parametrize("scene", SCENES)
@pytest.mark.parametrize("how", HOW)
def test_the_console_end_in_each_scene(
    scene: str,
    how: str,
    bench_factory: Callable[..., ServerBench],
    probe: Probe,
    report_attachments: Callable[[str, Callable[[], str]], None],
) -> None:
    bench = bench_factory(gripper=scene == "gripper")
    bench.start_server(console="own" if WINDOWS else "plain")
    report_attachments("server console output at the end", bench.log_tail)
    bench.set_scene(scene)
    asked_ns = time.perf_counter_ns()
    try:
        ended = bench.end(how)
    except Unsupported as exc:
        pytest.skip(f"Windows: {exc}; the manual form is the first item of the runbook")
    snap = bench.fake.snapshot()
    received = bench.fake.received()
    disables = [r for r in received if r.name == "disablerobot" and r.time_ns >= asked_ns]
    closes = [r for r in received if r.name == "modbusclose" and r.time_ns >= asked_ns]
    probe.record("close_to_end_s", round(ended.seconds_s, 3))
    probe.record("exit_code", "none (killed)" if ended.exit_code is None else ended.exit_code)
    probe.record("log_ends_with_the_last_step", LAST_STEP in ended.last_log_line)
    probe.record("log_last_message", ended.last_log_line[:100])
    probe.record(
        "disable_arrived_after_s",
        round((disables[0].time_ns - asked_ns) / 1e9, 3) if disables else "never",
    )
    probe.record("arm_reads_disabled", not snap.enabled)
    probe.record("modbus_close_count", len(closes))
    if scene == "stopdrag_unanswered":
        return  # the documented known limit (session.md 10.1): recorded, not judged
    assert ended.exit_code is not None, "the process did not end by itself within 12 s"
    assert ended.seconds_s <= EXIT_LIMIT_S, f"it took {ended.seconds_s:.2f} s"
    assert LAST_STEP in ended.last_log_line, ended.last_log_line
    assert not snap.enabled, "the arm was left enabled"
    if scene == "gripper":
        assert closes, "no ModbusClose reached the fake robot"
