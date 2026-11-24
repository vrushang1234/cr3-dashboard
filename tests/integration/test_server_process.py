"""T2.11 criteria 8 and 9 and T4.9: the server as a real process, with `--sim` and without."""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from backend.session.phase_lock import PhaseRecord, write_phase_lock
from backend.sim import FakeRobot, FakeRobotConfig
from tests.coreutil import config_document, robot_entry, write_config
from tests.portutil import free_port
from tests.serverutil import BASE, ServerRig, request
from tests.support import wait_until
from tests.wsutil import control

REPO_ROOT = Path(__file__).resolve().parents[2]
POSIX = os.name == "posix"


class ServerProcess:
    """`python -m backend.api` as a child process with a temporary data directory."""

    def __init__(
        self, tmp_path: Path, *args: str, config: Path | None = None, port: int | None = None
    ) -> None:
        self.port = port if port is not None else free_port()
        self.data_dir = tmp_path / "data"
        self.data_dir.mkdir(exist_ok=True)
        self.log = tmp_path / "server.out"
        command = [
            sys.executable,
            "-m",
            "backend.api",
            "--port",
            str(self.port),
            "--data-dir",
            str(self.data_dir),
            *args,
        ]
        if config is not None:
            command += ["--config", str(config)]
        env = {**os.environ, "CR3_ROBOT_LOCK_PATH": str(tmp_path / "robot.lock")}
        self._out = self.log.open("wb")
        self.proc = subprocess.Popen(
            command,
            cwd=REPO_ROOT,
            env=env,
            stdout=self._out,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            creationflags=0 if POSIX else subprocess.CREATE_NEW_PROCESS_GROUP,  # type: ignore[attr-defined]
        )
        _STARTED.append(self)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def get(self, path: str, token: str | None = None) -> httpx.Response:
        headers = {"X-CR3-Token": token} if token else {}
        return httpx.get(f"{self.base}{BASE}{path}", headers=headers, timeout=5.0)

    def wait_healthy(self, timeout_s: float = 25.0) -> dict[str, Any]:
        deadline = time.perf_counter() + timeout_s
        while time.perf_counter() < deadline:
            if self.proc.poll() is not None:
                raise AssertionError(f"the server ended early: {self.output()}")
            try:
                response = self.get("/health")
                if response.status_code == 200:
                    body: dict[str, Any] = response.json()
                    return body
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        raise AssertionError(f"the server did not come up: {self.output()}")

    def output(self) -> str:
        self._out.flush()
        return self.log.read_text(encoding="utf-8", errors="replace")

    def interrupt(self) -> None:
        if POSIX:
            self.proc.send_signal(signal.SIGINT)
        else:
            self.proc.send_signal(signal.CTRL_BREAK_EVENT)  # type: ignore[attr-defined]

    def terminate(self) -> None:
        if POSIX:
            self.proc.send_signal(signal.SIGTERM)
        else:
            self.proc.send_signal(signal.CTRL_BREAK_EVENT)  # type: ignore[attr-defined]

    def wait(self, timeout_s: float) -> int:
        return self.proc.wait(timeout=timeout_s)

    def kill(self) -> None:
        """Kill the child and its children (the fake robots of a `--sim` server, which a killed
        parent leaves to init), and close the log. Safe to call again."""
        kids = children_of(self.proc.pid)  # taken first: after the kill they are re-parented
        if self.proc.poll() is None:
            if POSIX:
                self.proc.kill()
            else:  # the whole tree
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(self.proc.pid)],
                    capture_output=True,
                    check=False,
                )
            self.proc.wait(timeout=10)
        for kid in kids:
            with contextlib.suppress(OSError):
                os.kill(kid, signal.SIGKILL)
        self._out.close()


_STARTED: list[ServerProcess] = []


@pytest.fixture(autouse=True)
def _end_every_server() -> Iterator[None]:
    """Whatever a test started (also one it did not hand to `processes`) is ended when the
    test ends, by whichever way it ended: passed, failed or timed out."""
    yield
    while _STARTED:
        _STARTED.pop().kill()


@pytest.fixture
def processes() -> Iterator[list[ServerProcess]]:
    started: list[ServerProcess] = []
    yield started
    for process in started:
        process.kill()


def start_sim(tmp_path: Path, processes: list[ServerProcess], robots: int = 1) -> ServerProcess:
    entries = [robot_entry(f"r{i}", f"127.0.0.{i + 1}") for i in range(robots)]
    config = write_config(tmp_path / "cfg" / "config.yaml", config_document(robots=entries))
    process = ServerProcess(tmp_path, "--sim", config=config)
    processes.append(process)
    process.wait_healthy()
    return process


def children_of(pid: int) -> list[int]:
    if not sys.platform.startswith("linux"):
        return []
    found: list[int] = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                stat = (entry / "stat").read_text(encoding="utf-8")
            except OSError:
                continue
            if int(stat.rsplit(")", 1)[1].split()[1]) == pid:
                found.append(int(entry.name))
    return found


# -- --sim ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("robots", [1, 2])
def test_sim_serves_health_bootstrap_and_state_and_the_simulator_route_exists(
    tmp_path: Path, processes: list[ServerProcess], robots: int
) -> None:
    server = start_sim(tmp_path, processes, robots)
    health = server.get("/health").json()
    assert health["status"] == "ok"
    assert health["sim"] is True
    info = json.loads((server.data_dir / "state" / "server.json").read_text(encoding="utf-8"))
    assert info["port"] == server.port
    assert info["sim"] is True
    assert "token" not in json.dumps(info)
    # the token is in no file the server wrote
    unauthorised = server.get("/bootstrap")
    assert unauthorised.status_code == 401
    if POSIX:
        assert len(children_of(server.proc.pid)) >= robots  # one fake robot process per robot


def test_a_second_server_on_the_same_data_directory_exits_5(
    tmp_path: Path, processes: list[ServerProcess]
) -> None:
    first = start_sim(tmp_path, processes)
    config = tmp_path / "cfg" / "config.yaml"
    second = ServerProcess(tmp_path, "--sim", config=config)
    processes.append(second)
    assert second.wait(20.0) == 5
    assert "already running" in second.output().lower() or str(first.proc.pid) in second.output()
    assert first.get("/health").status_code == 200  # the first is untouched


def test_a_busy_port_exits_6(tmp_path: Path, processes: list[ServerProcess]) -> None:
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    try:
        config = write_config(tmp_path / "cfg" / "config.yaml", config_document())
        process = ServerProcess(tmp_path, "--sim", config=config, port=blocker.getsockname()[1])
        processes.append(process)
        assert process.wait(20.0) == 6
        assert "Traceback" not in process.output()
    finally:
        blocker.close()


def test_an_invalid_configuration_exits_4(tmp_path: Path, processes: list[ServerProcess]) -> None:
    bad = tmp_path / "cfg" / "config.yaml"
    bad.parent.mkdir(parents=True)
    bad.write_text("config_version: 1\nrobots: []\n", encoding="utf-8")
    process = ServerProcess(tmp_path, "--sim", config=bad)
    processes.append(process)
    assert process.wait(20.0) == 4
    assert "Traceback" not in process.output()


@pytest.mark.serial  # d: signals the server process (SIGINT, SIGTERM)
@pytest.mark.skipif(not POSIX, reason="SIGINT and SIGTERM are the POSIX exit paths")
@pytest.mark.parametrize("which", ["interrupt", "terminate"])
def test_sigint_and_sigterm_end_the_server_within_4_s_and_leave_nothing_behind(
    tmp_path: Path, processes: list[ServerProcess], which: str
) -> None:
    server = start_sim(tmp_path, processes)
    pid = server.proc.pid
    kids = children_of(pid)
    assert kids
    started = time.perf_counter()
    getattr(server, which)()
    code = server.wait(10.0)
    assert time.perf_counter() - started <= 4.0 + 1.0
    assert code in ((0, 130) if which == "interrupt" else (0, 143, -15))
    assert not (server.data_dir / "state" / "server.json").exists()
    for kid in kids:
        assert (
            not Path(f"/proc/{kid}").exists()
            or "Z"
            in Path(f"/proc/{kid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0]
        )
    assert "Traceback" not in server.output()


# -- T4.9: the arm is disabled on exit ---------------------------------------------------------


class RealRobotRig:
    """A fake robot at a loopback address that the server treats as a real robot."""

    def __init__(self, tmp_path: Path, fake: FakeRobot, passed: int = 1) -> None:
        entry = robot_entry(
            "r0",
            "127.0.0.1",
            address={
                "dashboard_port": fake.dashboard_port,
                "motion_port": fake.motion_port,
                "feedback_port": fake.feedback_port,
            },
        )
        self.config = write_config(
            tmp_path / "cfg" / "config.yaml", config_document(robots=[entry])
        )
        data = tmp_path / "data"
        write_phase_lock(data, [PhaseRecord("r0", "127.0.0.1", passed, ())])


@pytest.mark.serial  # d: signals the server process (SIGINT, SIGTERM)
def test_a_stopped_server_disables_an_enabled_arm_on_sigint_and_sigterm(
    tmp_path: Path, fake_robot_factory: Any, processes: list[ServerProcess]
) -> None:
    pytest.importorskip("fastapi")
    if not POSIX:
        pytest.skip("covered by the Windows console-event test")
    results: dict[str, tuple[int, int]] = {}
    for which in ("interrupt", "terminate"):
        fake = fake_robot_factory(FakeRobotConfig(time_scale=20.0, initial_enabled=True))
        folder = tmp_path / which
        folder.mkdir()
        rig = RealRobotRig(folder, fake)
        server = ServerProcess(folder, config=rig.config)
        processes.append(server)
        server.wait_healthy()
        wait_until(lambda f=fake: f.snapshot().connections_open["dashboard"] >= 1, 10.0, "linked")
        wait_until(lambda f=fake: f.snapshot().robot_mode == 5, 5.0, "enabled by someone else")
        fake.clear_received()
        started = time.perf_counter()
        getattr(server, which)()
        code = server.wait(10.0)
        elapsed = time.perf_counter() - started
        assert elapsed <= 4.5
        names = [r.name for r in fake.received()]
        results[which] = (code, names.count("disablerobot"))
        assert not fake.snapshot().enabled, which
    assert results["interrupt"][0] in (0, 130)
    assert results["terminate"][0] in (0, 143, -15)
    assert results["interrupt"][1] >= 1
    assert results["terminate"][1] >= 1


@pytest.mark.serial  # d: signals the server process (SIGINT)
def test_an_arm_in_error_gets_no_disable_on_exit(
    tmp_path: Path, fake_robot_factory: Any, processes: list[ServerProcess]
) -> None:
    if not POSIX:
        pytest.skip("POSIX signals")
    fake = fake_robot_factory(FakeRobotConfig(time_scale=20.0, initial_enabled=True))
    rig = RealRobotRig(tmp_path, fake)
    server = ServerProcess(tmp_path, config=rig.config)
    processes.append(server)
    server.wait_healthy()
    wait_until(lambda: fake.snapshot().connections_open["dashboard"] >= 1, 10.0, "linked")
    fake.set_alarms(controller=[17])
    wait_until(lambda: fake.snapshot().robot_mode == 9, 3.0)
    time.sleep(0.8)
    fake.clear_received()
    server.interrupt()
    server.wait(10.0)
    assert "disablerobot" not in [r.name for r in fake.received()]


@pytest.mark.serial  # d: signals the server process (SIGINT)
def test_a_robot_that_never_answers_does_not_hold_the_exit_beyond_4_5_s(
    tmp_path: Path, fake_robot_factory: Any, processes: list[ServerProcess]
) -> None:
    if not POSIX:
        pytest.skip("POSIX signals")
    fake = fake_robot_factory(FakeRobotConfig(time_scale=20.0, initial_enabled=True))
    rig = RealRobotRig(tmp_path, fake)
    server = ServerProcess(tmp_path, config=rig.config)
    processes.append(server)
    server.wait_healthy()
    wait_until(lambda: fake.snapshot().connections_open["dashboard"] >= 1, 10.0, "linked")
    fake.faults.silent_commands = frozenset({"disablerobot"})
    started = time.perf_counter()
    server.interrupt()
    server.wait(10.0)
    assert time.perf_counter() - started <= 4.5


@pytest.mark.serial  # d: kills the server process
def test_a_killed_server_leaves_the_arm_enabled_and_is_the_known_limit(
    tmp_path: Path, fake_robot_factory: Any, processes: list[ServerProcess]
) -> None:
    fake = fake_robot_factory(FakeRobotConfig(time_scale=20.0, initial_enabled=True))
    rig = RealRobotRig(tmp_path, fake)
    server = ServerProcess(tmp_path, config=rig.config)
    processes.append(server)
    server.wait_healthy()
    wait_until(lambda: fake.snapshot().connections_open["dashboard"] >= 1, 10.0, "linked")
    server.kill()
    time.sleep(0.5)
    assert fake.snapshot().enabled is True


# -- the same shutdown sequence, entered in-process with a session-enabled arm ---------------


def enable_through_the_api(rig: ServerRig) -> None:
    client, _welcome, _states = control(rig, "tab-a")
    try:
        wait_until(
            lambda: request(rig, "GET", "/robots/r0/state").json()["control"]["at_rest"],
            5.0,
            "at rest",
        )
        token = request(
            rig, "POST", "/robots/r0/confirmations", client_id="tab-a", json={"action": "enable"}
        ).json()["token"]
        response = request(
            rig, "POST", "/robots/r0/enable", client_id="tab-a", json={"confirm_token": token}
        )
        assert response.status_code == 202, response.text
        wait_until(
            lambda: request(rig, "GET", "/robots/r0/state").json()["state"] == "enabled_idle",
            6.0,
            "enabled_idle",
        )
    finally:
        client.close()


@pytest.mark.serial  # a: the shutdown within 4.0 s
def test_the_shutdown_sequence_disables_a_session_enabled_arm_within_4_s(
    server_factory: Any,
) -> None:
    rig = server_factory(robots=1)
    enable_through_the_api(rig)
    rig.fakes[0].clear_received()
    started = time.perf_counter()
    rig.runtime.request_shutdown("test")
    assert rig.runtime.wait_shutdown(6.0)
    assert time.perf_counter() - started <= 4.0
    assert [r.name for r in rig.fakes[0].received()].count("disablerobot") == 1
    assert rig.fakes[0].snapshot().enabled is False


def test_the_shutdown_sequence_sends_no_disable_from_error(server_factory: Any) -> None:
    rig = server_factory(robots=1)
    enable_through_the_api(rig)
    rig.fakes[0].set_alarms(controller=[17])
    wait_until(
        lambda: request(rig, "GET", "/robots/r0/state").json()["state"] == "error", 5.0, "error"
    )
    rig.fakes[0].clear_received()
    rig.runtime.request_shutdown("test")
    assert rig.runtime.wait_shutdown(6.0)
    assert "disablerobot" not in [r.name for r in rig.fakes[0].received()]


@pytest.mark.serial  # a: the shutdown within 4.5 s
def test_a_robot_that_never_answers_the_disable_does_not_hold_the_shutdown(
    server_factory: Any,
) -> None:
    rig = server_factory(robots=1)
    enable_through_the_api(rig)
    rig.fakes[0].faults.silent_commands = frozenset({"disablerobot"})
    started = time.perf_counter()
    rig.runtime.request_shutdown("test")
    assert rig.runtime.wait_shutdown(8.0)
    assert time.perf_counter() - started <= 4.5


def test_a_second_shutdown_request_is_ignored(server_factory: Any) -> None:
    rig = server_factory(robots=1)
    rig.runtime.request_shutdown("first")
    rig.runtime.request_shutdown("second")
    assert rig.runtime.wait_shutdown(6.0)
