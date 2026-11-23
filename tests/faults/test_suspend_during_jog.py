"""The test `suspend_server` exists for (BOARD.md rulings 102(a) and 106, `tools.md` 10): the real
server process, frozen by the tool for about 1 s in the middle of a jog on the fake robot.

The fake robot runs in this test process; the server is `python -m backend.api` on it (not
simulated, Phase 4 passed for that robot), driven over `/ws/control` as in
`tests/integration/test_kill_server.py`; the tool is run as `python -m backend.tools.suspend_server`
with a configuration naming the server's data directory. Checked on the fake robot's record and
through the API:

- while frozen, no `ServoJ` arrives;
- once it runs again the motion ends with a fault (`loop_stalled` is expected: the loop finds
  that more than `MAX_SEND_GAP_S` passed since its last send), Stop is latched with that cause,
  `ResetRobot()` arrives after the last `ServoJ` (by at least one tick period) and no `ServoJ`
  after it, and the fake arm does not move after the reset;
- Clear Stop, then a new jog, work.

Real processes and real time: serial.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from backend.sim import FakeRobotConfig
from tests.conftest import FakeRobotFactory
from tests.coreutil import config_document, robot_entry, write_config
from tests.integration.test_kill_server import Bench, Jog, servers, servojs, start_jog
from tests.integration.test_server_process import REPO_ROOT, ServerProcess
from tests.motionrig import LIMITS_DEG, TICK_S, ms
from tests.support import wait_until

pytestmark = pytest.mark.serial  # d: suspends the server process during a jog
__all__ = ["servers"]  # the fixture, imported for this module's tests

FREEZE_S = 1.0
ARRIVAL_TOL_NS = 2_000_000


@dataclass
class ToolRun:
    """The tool as a subprocess, its lines stamped as they arrive."""

    proc: subprocess.Popen[str]
    seen: list[tuple[int, str]] = field(default_factory=list)
    thread: threading.Thread | None = None

    def __post_init__(self) -> None:
        self.thread = threading.Thread(target=self._read, daemon=True, name="tool-lines")
        self.thread.start()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self.seen.append((time.perf_counter_ns(), line.rstrip("\n")))

    def wait(self, match: Callable[[str], bool], what: str, timeout_s: float = 15.0) -> int:
        wait_until(lambda: any(match(t) for _, t in self.seen), timeout_s, what)
        return next(at for at, t in self.seen if match(t))

    def finish(self) -> int:
        code = self.proc.wait(timeout=10)
        if self.thread is not None:
            self.thread.join(5.0)
        if self.proc.stdout is not None:
            self.proc.stdout.close()
        return code


def tool_config(bench: Bench) -> Path:
    """The same robot, with `server.data_dir` the running server's data directory."""
    assert bench.process is not None
    fake = bench.fake
    entry = robot_entry(
        "r0",
        "127.0.0.1",
        address={
            "dashboard_port": fake.dashboard_port,
            "motion_port": fake.motion_port,
            "feedback_port": fake.feedback_port,
        },
        joint_limits_deg=[list(pair) for pair in LIMITS_DEG],
    )
    document = config_document(robots=[entry], server={"data_dir": str(bench.process.data_dir)})
    return write_config(bench.tmp_path / "tool" / "config.yaml", document)


def records(bench: Bench) -> list[dict[str, Any]]:
    assert bench.process is not None
    path = bench.process.data_dir / "state" / "motion-records" / "r0.jsonl"
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]


def test_a_server_frozen_during_a_jog_latches_a_fault_and_resets_after_the_last_servoj(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory, servers: list[ServerProcess]
) -> None:
    fake = fake_robot_factory(FakeRobotConfig(time_scale=20.0))
    bench = Bench(tmp_path, fake, servers)
    bench.start()
    assert bench.process is not None
    tab, jog, _start, _first = start_jog(bench, 0.25)
    config = tool_config(bench)
    t_tool = time.perf_counter_ns()
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "backend.tools.suspend_server",
            "--after",
            "0",
            "--for",
            str(FREEZE_S),
            "--config",
            str(config),
        ],
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        start_new_session=os.name == "posix",
    )
    run = ToolRun(proc)
    try:
        frozen_seen = run.wait(lambda t: t == "FROZEN", "FROZEN")
        running_seen = run.wait(lambda t: t.startswith("RUNNING AGAIN after "), "RUNNING AGAIN")
        assert run.finish() == 0, run.seen
    finally:
        if proc.poll() is None:
            proc.kill()
            run.finish()
    texts = [t for _, t in run.seen]
    assert texts[0].startswith(f"Freezing the dashboard server (pid {bench.process.proc.pid})")
    # -- while frozen, nothing reaches the robot ------------------------------------------------
    during = [
        r
        for r in fake.received()
        if frozen_seen + 5_000_000 < r.time_ns < frozen_seen + int((FREEZE_S - 0.1) * 1e9)
    ]
    assert not during, [(r.name, ms(r.time_ns - frozen_seen)) for r in during]
    before = servojs(fake, t_tool)
    assert before, "precondition: the jog was streaming when the tool started"
    # -- once it runs again: a fault, Stop latched, the reset after the last ServoJ -----------
    ended = tab.wait_for(
        lambda m: (
            m.get("type") == "motion_state"
            and m.get("motion_id") == jog.motion_id
            and m.get("status") == "ended"
        ),
        5.0,
        "the motion to end",
        keepalive=True,
    )
    jog.stop_beating()
    assert ended["end_reason"] == "fault", ended
    wait_until(lambda: bench.state()["control"]["stop"]["latched"], 3.0, "Stop latched")
    stop = bench.state()["control"]["stop"]
    wait_until(
        lambda: any(r["motion_id"] == jog.motion_id for r in records(bench)), 5.0, "the record"
    )
    record = next(r for r in records(bench) if r["motion_id"] == jog.motion_id)
    assert record["fault"] == "loop_stalled", (
        f"the fault after the freeze is {record['fault']!r} (expected loop_stalled); "
        f"Stop cause {stop['cause']!r}"
    )
    assert stop["cause"] == record["fault"], (stop, record["fault"])
    wait_until(
        lambda: any(r.name == "resetrobot" and r.time_ns > t_tool for r in fake.received()),
        3.0,
        "ResetRobot()",
    )
    reset = next(r for r in fake.received() if r.name == "resetrobot" and r.time_ns > t_tool)
    assert reset.time_ns > running_seen - int(0.5e9)
    time.sleep(1.2)
    sent = servojs(fake, t_tool)
    late = [r for r in sent if r.time_ns > reset.time_ns]
    assert not late, f"{len(late)} ServoJ after ResetRobot(): {late[0].text}"
    last = sent[-1]
    assert reset.time_ns - last.time_ns >= TICK_S * 1e9 - ARRIVAL_TOL_NS, ms(
        reset.time_ns - last.time_ns
    )
    # the arm does not move after the reset (ruling 106: less than 0.1 deg; here over 1 s)
    rest_a = fake.snapshot().joints_deg
    time.sleep(1.0)
    rest_b = fake.snapshot().joints_deg
    moved = max(abs(a - b) for a, b in zip(rest_a, rest_b, strict=True))
    assert moved < 0.05, f"the arm moved {moved:.3f} deg after the reset"
    assert len([r for r in fake.received() if r.name == "resetrobot" and r.time_ns > t_tool]) == 1
    # -- Clear Stop, then a new jog -----------------------------------------------------------
    wait_until(lambda: bench.state()["control"]["stop"]["phase"] == "at_rest", 5.0, "at rest")
    response = bench.rest("POST", "/robots/r0/clear-stop")
    assert response.status_code == 202, response.text
    wait_until(lambda: not bench.state()["control"]["stop"]["latched"], 5.0, "Stop cleared")
    # Clear Stop is an operation; a jog while it is still pending is refused as busy
    wait_until(lambda: bench.state()["control"]["operation"] is None, 5.0, "Clear Stop done")
    if bench.state()["state"] != "enabled_idle":
        bench.enable()
    count = fake.snapshot().servoj_total
    again = Jog(tab).hold()
    try:
        assert again.answer["status"] == "started", (
            {k: again.answer.get(k) for k in ("status", "code", "message")},
            bench.state()["state"],
        )
        wait_until(lambda: fake.snapshot().servoj_total > count + 5, 3.0, "streaming again")
        time.sleep(0.2)
        again.release()
        done = tab.wait_for(
            lambda m: (
                m.get("type") == "motion_state"
                and m.get("motion_id") == again.motion_id
                and m.get("status") == "ended"
            ),
            4.0,
            "the new jog to end",
            keepalive=True,
        )
        assert done["end_reason"] == "released", done
    finally:
        again.stop_beating()
        tab.close()
