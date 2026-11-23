"""`M5-phase3-motion.md` 10.3, the kill-the-server test (`PLAN.md` item 16).

The fake robot runs in this test process, so it outlives the server; the server is a real
subprocess started without `--sim`, configured with the fake robot's ports on 127.0.0.1, a
temporary data directory holding a phase-lock file with `passed: 4` for that robot, and
`CR3_ROBOT_LOCK_PATH` set to a temporary file. The test enables through the API, opens
`/ws/control`, starts a J1+ jog, sends heartbeats, and after 1.0 s of motion kills the server
outright (`Process.kill()`: no shutdown code runs). Then, on the fake robot: the last `ServoJ`
arrived before the kill, no command of any kind arrives afterwards, the arm is at rest within
1.0 s, its final J1 is within the guard window of the last target, the other joints did not
move, and the arm is still enabled (the known limit of `PLAN.md` item 21). A restarted server
finds the arm enabled but not claimed and refuses to jog until Enable is pressed again.

Variants: fractions 0.05 and 1.0; and (POSIX only) the server suspended with `SIGSTOP` for 2 s and
resumed: the arm stops, and on resume the motion does not continue, no `ServoJ` jumps, and the
motion has ended (`loop_stalled` or `heartbeat_lost`) or Stop is latched.

Real processes and real time: serial.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import signal
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from websockets.exceptions import ConnectionClosed

from backend.session.phase_lock import PhaseRecord, write_phase_lock
from backend.sim import FakeRobot, FakeRobotConfig
from tests.conftest import FakeRobotFactory
from tests.coreutil import config_document, robot_entry, write_config
from tests.integration.test_server_process import REPO_ROOT, ServerProcess
from tests.motionrig import GUARD_CEILING_DEG, GUARD_LAG_S, GUARD_MARGIN_DEG, LIMITS_DEG, ms
from tests.motionrig import parse_servoj as servoj_targets
from tests.serverutil import BASE
from tests.support import wait_until
from tests.unit.tools.test_ui_build import write_build
from tests.wsutil import WsClient, control

pytestmark = pytest.mark.serial  # d: kills the server process

POSIX = os.name == "posix"
J1_CAP_DEG_S = 18.0  # the default joint cap; J1's lever arm allows all of it (motion.md 9.2)
MOVE_S = 1.0  # of motion before the kill


@pytest.fixture
def servers() -> Iterator[list[ServerProcess]]:
    started: list[ServerProcess] = []
    yield started
    for process in started:
        if POSIX and process.proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                process.proc.send_signal(signal.SIGCONT)
        process.kill()


class Bench:
    """The fake robot, the configuration and data directory, and the server processes on them."""

    def __init__(self, tmp_path: Path, fake: FakeRobot, servers: list[ServerProcess]) -> None:
        self.tmp_path = tmp_path
        self.fake = fake
        self.servers = servers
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
        self.config = write_config(
            tmp_path / "cfg" / "config.yaml", config_document(robots=[entry])
        )
        write_phase_lock(tmp_path / "data", [PhaseRecord("r0", "127.0.0.1", 4, ())])
        self.ui = tmp_path / "ui"
        sha = hashlib.sha256(
            (REPO_ROOT / "backend" / "api" / "openapi.json").read_bytes()
        ).hexdigest()
        write_build(self.ui, sha=sha)
        self.process: ServerProcess | None = None
        self.shim = SimpleNamespace()

    def start(self) -> None:
        process = ServerProcess(self.tmp_path, "--ui-dir", str(self.ui), config=self.config)
        self.servers.append(process)
        self.process = process
        process.wait_healthy()
        page = httpx.get(f"{process.base}/", timeout=5.0).text
        found = re.search(r'content="([0-9A-Za-z_\-]{16,})"', page)
        assert found, page
        self.shim = SimpleNamespace(ws_base=f"ws://127.0.0.1:{process.port}", token=found.group(1))
        wait_until(lambda: self.fake.snapshot().connections_open["dashboard"] >= 1, 10.0, "linked")

    def rest(self, method: str, path: str, **kw: Any) -> httpx.Response:
        assert self.process is not None
        headers = {"X-CR3-Token": self.shim.token, "X-CR3-Client": "tab-a"}
        return httpx.request(
            method, f"{self.process.base}{BASE}{path}", headers=headers, timeout=10.0, **kw
        )

    def state(self) -> dict[str, Any]:
        body: dict[str, Any] = self.rest("GET", "/robots/r0/state").json()
        return body

    def wait_state(self, name: str, timeout_s: float = 10.0) -> None:
        wait_until(lambda: self.state()["state"] == name, timeout_s, name)

    def enable(self) -> None:
        wait_until(lambda: self.state()["control"]["at_rest"], 10.0, "at rest")
        token = self.rest("POST", "/robots/r0/confirmations", json={"action": "enable"}).json()[
            "token"
        ]
        response = self.rest("POST", "/robots/r0/enable", json={"confirm_token": token})
        assert response.status_code == 202, response.text
        self.wait_state("enabled_idle")
        wait_until(lambda: self.state()["motion_link"]["state"] == "up", 10.0, "motion up")

    def set_speed(self, fraction: float) -> None:
        response = self.rest("PUT", "/robots/r0/speed", json={"fraction": fraction})
        assert response.status_code == 200, response.text


class Jog:
    """One held jog over `/ws/control`: `motion_start`, then a heartbeat every 100 ms."""

    def __init__(self, tab: WsClient, joint: int = 1, direction: int = 1) -> None:
        self.tab = tab
        self.motion_id = str(uuid.uuid4())
        self._stop = threading.Event()
        self._lock = threading.Lock()
        tab.send(
            {
                "type": "motion_start",
                "robot_id": "r0",
                "motion_id": self.motion_id,
                "t_ms": time.perf_counter() * 1000.0,
                "motion": {"kind": "joint_jog", "joint": joint, "direction": direction},
            }
        )
        self.answer = tab.wait_for(
            lambda m: m.get("type") == "motion_state" and m.get("motion_id") == self.motion_id,
            3.0,
            "the answer to motion_start",
        )
        self._thread: threading.Thread | None = None

    def hold(self) -> Jog:
        self._thread = threading.Thread(target=self._beat, name="test-ws-heartbeat", daemon=True)
        self._thread.start()
        return self

    def _beat(self) -> None:
        n = 0
        deadline = time.perf_counter()
        while not self._stop.is_set():
            deadline += 0.1
            delay = deadline - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            n += 1
            try:
                self.tab.send(
                    {
                        "type": "motion_heartbeat",
                        "robot_id": "r0",
                        "motion_id": self.motion_id,
                        "n": n,
                        "t_ms": time.perf_counter() * 1000.0,
                    }
                )
            except OSError, ConnectionClosed:  # the server is gone
                return

    def stop_beating(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(2.0)

    def release(self) -> None:
        self.stop_beating()
        self.tab.send(
            {
                "type": "motion_stop",
                "robot_id": "r0",
                "motion_id": self.motion_id,
                "t_ms": time.perf_counter() * 1000.0,
                "reason": "pointerup",
            }
        )


def servojs(fake: FakeRobot, after_ns: int = 0) -> list[Any]:
    return [r for r in fake.received() if r.name == "servoj" and r.time_ns > after_ns]


def wait_rest_start(fake: FakeRobot, timeout_s: float = 3.0, still_s: float = 0.3) -> int:
    """The `perf_counter_ns` from which no joint of the fake arm changed by more than 1e-6 deg."""
    deadline = time.perf_counter() + timeout_s
    last = fake.snapshot().joints_deg
    since = time.perf_counter_ns()
    while time.perf_counter() < deadline:
        time.sleep(0.005)
        joints = fake.snapshot().joints_deg
        now = time.perf_counter_ns()
        if max(abs(a - b) for a, b in zip(joints, last, strict=True)) > 1e-6:
            last, since = joints, now
        elif now - since >= still_s * 1e9:
            return since
    raise AssertionError("the fake arm did not come to rest")


def start_jog(bench: Bench, fraction: float) -> tuple[WsClient, Jog, tuple[float, ...], int]:
    """Enable, set the fraction, hold a J1+ jog for MOVE_S of real motion."""
    tab, _welcome, _states = control(bench.shim, "tab-a")  # type: ignore[arg-type]
    bench.enable()
    if fraction != 0.25:
        bench.set_speed(fraction)
    start = bench.fake.snapshot().joints_deg
    jog = Jog(tab).hold()
    assert jog.answer["status"] == "started", jog.answer
    wait_until(lambda: bool(servojs(bench.fake)), 3.0, "the first ServoJ")
    first = servojs(bench.fake)[0].time_ns
    # precondition from the fake robot's side: the arm really moves under the stream
    wait_until(
        lambda: bench.fake.snapshot().joint_speeds_deg_s[0] > 0.5 * fraction * J1_CAP_DEG_S,
        3.0,
        "J1 moving",
    )
    remaining = MOVE_S - (time.perf_counter_ns() - first) / 1e9
    if remaining > 0:
        time.sleep(remaining)
    return tab, jog, start, first


@pytest.mark.parametrize("fraction", [0.25, 0.05, 1.0])
def test_a_killed_server_leaves_the_arm_at_rest_and_still_enabled(
    tmp_path: Path,
    fake_robot_factory: FakeRobotFactory,
    servers: list[ServerProcess],
    fraction: float,
) -> None:
    fake = fake_robot_factory(FakeRobotConfig(time_scale=20.0))
    bench = Bench(tmp_path, fake, servers)
    bench.start()
    tab, jog, start, _first = start_jog(bench, fraction)
    assert bench.process is not None
    assert servojs(fake)[-1].time_ns > time.perf_counter_ns() - 0.1e9, "precondition: streaming"
    t_kill = time.perf_counter_ns()
    bench.process.proc.kill()  # SIGKILL / TerminateProcess: no shutdown code runs
    bench.process.proc.wait(timeout=10)
    t_dead = time.perf_counter_ns()
    jog.stop_beating()
    tab.close()

    rest_from = wait_rest_start(fake, 3.0)
    time.sleep(0.5)  # anything the dead server could still send would have arrived by now
    sent = servojs(fake)
    last = sent[-1]
    # the last ServoJ was read before the server was gone (5 ms for the fake robot's reader)
    assert last.time_ns <= t_dead + 5_000_000, ms(last.time_ns - t_dead)
    late = [r.text for r in fake.received() if r.time_ns > t_dead + 5_000_000]
    assert not late, f"commands arrived after the kill: {late}"
    assert ms(rest_from - t_kill) <= 1000.0, f"at rest {ms(rest_from - t_kill)} ms after the kill"
    final = fake.snapshot().joints_deg
    window = min(GUARD_CEILING_DEG, GUARD_MARGIN_DEG + GUARD_LAG_S * fraction * J1_CAP_DEG_S)
    assert abs(final[0] - servoj_targets(last.text)[0]) <= window
    assert final[0] > start[0] + 0.5 * fraction * J1_CAP_DEG_S * MOVE_S, "J1 had not moved"
    for j in range(1, 6):
        assert abs(final[j] - start[j]) <= 0.01, (j + 1, final[j], start[j])
    assert fake.snapshot().enabled is True, "PLAN.md item 21: a killed server cannot disable"
    assert fake.snapshot().servoj_total == len(sent)

    if fraction != 0.25:
        return
    # -- the restarted server finds the arm enabled, not claimed, and needs Enable again -------
    wait_until(lambda: fake.snapshot().connections_open["dashboard"] == 0, 10.0, "old links gone")
    bench.start()
    bench.wait_state("enabled_unclaimed")
    body = bench.state()
    assert body["control"]["session_enabled"] is False
    assert body["control"]["motion"] is None
    tab, _welcome, _states = control(bench.shim, "tab-a")  # type: ignore[arg-type]
    try:
        refused = Jog(tab)
        assert refused.answer["status"] == "refused", refused.answer
        assert refused.answer["code"] == "state_refused", refused.answer
        time.sleep(0.2)
        assert fake.snapshot().servoj_total == len(sent), "a ServoJ before Enable"
        bench.enable()
        again = Jog(tab).hold()
        assert again.answer["status"] == "started", again.answer
        wait_until(lambda: fake.snapshot().servoj_total > len(sent) + 3, 3.0, "moving again")
        time.sleep(0.2)
        again.release()
        ended = tab.wait_for(
            lambda m: m.get("type") == "motion_state" and m.get("status") == "ended",
            3.0,
            "ended",
            keepalive=True,
        )
        assert ended["end_reason"] == "released", ended
    finally:
        tab.close()


@pytest.mark.skipif(not POSIX, reason="SIGSTOP is POSIX only (M5 section 11)")
def test_a_suspended_server_stops_the_arm_and_the_motion_does_not_continue_on_resume(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory, servers: list[ServerProcess]
) -> None:
    fake = fake_robot_factory(FakeRobotConfig(time_scale=20.0))
    bench = Bench(tmp_path, fake, servers)
    bench.start()
    tab, jog, _start, _first = start_jog(bench, 0.25)
    assert bench.process is not None
    pid = bench.process.proc.pid
    t_stop = time.perf_counter_ns()
    os.kill(pid, signal.SIGSTOP)
    try:
        # the tab keeps sending heartbeats meanwhile; they reach the server late
        rest_from = wait_rest_start(fake, 3.0)
        assert ms(rest_from - t_stop) <= 1000.0, ms(rest_from - t_stop)
        remaining = 2.0 - (time.perf_counter_ns() - t_stop) / 1e9
        if remaining > 0:
            time.sleep(remaining)
        during = list(servojs(fake, t_stop + 5_000_000))
        assert not during, f"{len(during)} ServoJ from a suspended server"
        before_resume = servojs(fake)
        last_target = servoj_targets(before_resume[-1].text)
        resting = fake.snapshot().joints_deg
    finally:
        t_resume = time.perf_counter_ns()
        os.kill(pid, signal.SIGCONT)
    ended = tab.wait_for(
        lambda m: (
            m.get("type") == "motion_state"
            and m.get("motion_id") == jog.motion_id
            and m.get("status") == "ended"
        ),
        5.0,
        "the motion to end",
    )
    jog.stop_beating()
    time.sleep(1.0)
    after = servojs(fake, t_resume)
    for r in after:
        target = servoj_targets(r.text)
        assert target[0] <= last_target[0] + 1e-6, (r.text, last_target)
        for j in range(1, 6):
            assert abs(target[j] - last_target[j]) <= 1e-6, (r.text, last_target)
    final = fake.snapshot().joints_deg
    assert final[0] - resting[0] <= 0.05, "the motion continued after the resume"
    body = bench.state()
    assert body["control"]["motion"] is None
    latched = body["control"]["stop"]["latched"]
    assert ended["end_reason"] in ("heartbeat_lost", "fault") or latched, (ended, latched)
    tab.close()
