"""T7.16 (first part): the preflight tool takes the robot lock (M7 section 12.1, T7.5, F1).

Written from `docs/tasks/M7-hardening.md` section 12.1, `docs/architecture/preflight.md` and
`docs/architecture/tools.md` 1, without reading the tool's code first. The tool is run as a
subprocess (`python -m backend.tools.preflight`) against a fake robot on this machine; every test
judges it by its exit code, its output, the files it writes and the fake robot's record.

This file is in `integration/` and not in `unit/tools/` because every test starts processes.

Host used for "a robot that is not simulated": `0.0.0.0`. It is not a loopback address (so the
rule takes the lock) and on Linux a connection to it reaches a fake robot that listens on all
interfaces. On Windows a connection to `0.0.0.0` is refused, so those cases are skipped there.

The robot lock is always a temporary file (`CR3_ROBOT_LOCK_PATH`); the user's own is never used.

Breaks (one line of `backend/tools/preflight.py` each; results are in the T7.16 report):

- the lock is never taken: the refusal tests, `test_two_preflights_*` and
  `test_a_server_started_while_preflight_runs_*` fail;
- the lock is taken after the first connection: the refusal tests fail, because the fake robot
  counts a connection (`nothing_received`);
- the lock is never released: the four `test_main_gives_the_lock_back_*` tests fail. (The
  subprocess tests cannot see it: a process that ends frees its locks whatever the tool did.)
- the lock is taken for a loopback host: the `test_a_loopback_host_*` tests fail.
"""

from __future__ import annotations

import ast
import contextlib
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.core.platform_support import FileLock
from backend.robot.transport import TextChannel
from backend.sim import FakeRobot, FakeRobotConfig
from tests.childproc import Child, hold_file_lock, hold_instance
from tests.conftest import FakeRobotFactory
from tests.coreutil import config_document, robot_entry, write_config
from tests.serverutil import free_port
from tests.support import run_main, wait_until

REPO_ROOT = Path(__file__).resolve().parents[2]
CHECKOUT_DATA = REPO_ROOT / "data"  # the checkout's data folder: where the tool looks for a server
POSIX = os.name == "posix"
NOT_ON_WINDOWS = pytest.mark.skipif(
    sys.platform == "win32", reason="a connection to 0.0.0.0 is refused on Windows"
)
ALL_ZERO = {"dashboard": 0, "motion": 0, "feedback": 0}
REFUSAL = "Another dashboard server is already running (process {pid}, port {port})."
STOP_FIRST = "Stop the dashboard first."
FAST = ("--capture-seconds", "0.5", "--skip-multi-connection")
LONG = ("--capture-seconds", "30", "--skip-multi-connection")


# -- helpers --------------------------------------------------------------------------------------


@pytest.fixture
def lock_path(tmp_path: Path) -> Path:
    return tmp_path / "locks" / "robot.lock"


@pytest.fixture
def robot(fake_robot_factory: FakeRobotFactory) -> FakeRobot:
    """A fake robot that listens on every interface, so that `0.0.0.0` reaches it."""
    return fake_robot_factory(FakeRobotConfig(host="0.0.0.0"))


@pytest.fixture
def processes() -> Iterator[list[subprocess.Popen[str]]]:
    started: list[subprocess.Popen[str]] = []
    yield started
    for process in started:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                stream.close()


@pytest.fixture
def children() -> Iterator[list[Child]]:
    started: list[Child] = []
    yield started
    for child in started:
        with contextlib.suppress(Exception):
            child.kill()


@pytest.fixture
def checkout_data_untouched() -> Iterator[None]:
    """A refusal writes nothing into the checkout's own diagnostics folder."""
    before = files_below(CHECKOUT_DATA / "diagnostics")
    yield
    assert files_below(CHECKOUT_DATA / "diagnostics") == before


def tool_args(fake: FakeRobot, out_dir: Path, *extra: str, host: str | None = None) -> list[str]:
    return [
        "--host",
        host if host is not None else fake.host,
        "--dashboard-port",
        str(fake.dashboard_port),
        "--feedback-port",
        str(fake.feedback_port),
        "--out",
        str(out_dir),
        "--no-notes",
        *extra,
    ]


def environment(lock: Path) -> dict[str, str]:
    return {**os.environ, "PYTHONPATH": str(REPO_ROOT), "CR3_ROBOT_LOCK_PATH": str(lock)}


def start(
    processes: list[subprocess.Popen[str]],
    command: list[str],
    lock: Path,
    extra_env: dict[str, str] | None = None,
) -> subprocess.Popen[str]:
    process = subprocess.Popen(
        command,
        cwd=REPO_ROOT,
        env={**environment(lock), **(extra_env or {})},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    processes.append(process)
    return process


def start_tool(
    processes: list[subprocess.Popen[str]], lock: Path, args: list[str]
) -> subprocess.Popen[str]:
    return start(processes, [sys.executable, "-m", "backend.tools.preflight", *args], lock)


def finish(process: subprocess.Popen[str], timeout_s: float = 60.0) -> tuple[int, str]:
    """Wait for the process; return its exit code and its standard output and error together."""
    out, err = process.communicate(timeout=timeout_s)
    return process.returncode, out + err


def run_tool(
    processes: list[subprocess.Popen[str]], lock: Path, args: list[str]
) -> tuple[int, str]:
    return finish(start_tool(processes, lock, args))


def run_script(
    processes: list[subprocess.Popen[str]], lock: Path, script: str, args: list[str]
) -> tuple[int, str]:
    """Run the tool's `main` inside a short script that first injects one fault."""
    return finish(start(processes, [sys.executable, "-c", script, *args], lock))


def nothing_received(fake: FakeRobot) -> None:
    assert fake.snapshot().connections_total == ALL_ZERO  # not one connection
    assert fake.received() == ()  # not one command


def lock_is_free(lock: Path) -> bool:
    probe = FileLock(lock)
    if probe.acquire():
        probe.release()
        return True
    return False


def files_below(folder: Path) -> list[str]:
    if not folder.exists():
        return []
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*"))


def feedback_open(fake: FakeRobot) -> bool:
    return fake.snapshot().connections_open["feedback"] >= 1


class ServerProcess:
    """`python -m backend.api` for a robot that is not simulated (so it takes the robot lock)."""

    def __init__(self, tmp_path: Path, lock: Path, data_dir: Path) -> None:
        self.port = free_port()
        self.data_dir = data_dir
        config = write_config(
            tmp_path / "server-cfg" / "config.yaml",
            config_document(robots=[robot_entry("cr3", "127.0.0.1")]),
        )
        self.log = tmp_path / f"server-{self.port}.out"
        self._out = self.log.open("wb")
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "backend.api",
                "--port",
                str(self.port),
                "--data-dir",
                str(data_dir),
                "--config",
                str(config),
            ],
            cwd=REPO_ROOT,
            env=environment(lock),
            stdin=subprocess.DEVNULL,
            stdout=self._out,
            stderr=subprocess.STDOUT,
            creationflags=0 if POSIX else subprocess.CREATE_NEW_PROCESS_GROUP,  # type: ignore[attr-defined]
        )

    def output(self) -> str:
        self._out.flush()
        return self.log.read_text(encoding="utf-8", errors="replace")

    def wait_running(self, timeout_s: float = 30.0) -> None:
        """Until it has written server.json for itself (it holds both locks by then)."""
        info = self.data_dir / "state" / "server.json"
        deadline = time.perf_counter() + timeout_s
        while time.perf_counter() < deadline:
            if self.proc.poll() is not None:
                raise AssertionError(f"the server ended early: {self.output()}")
            if info.exists() and f'"port": {self.port}' in info.read_text(encoding="utf-8"):
                return
            time.sleep(0.05)
        raise AssertionError(f"the server did not start: {self.output()}")

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGINT if POSIX else signal.CTRL_BREAK_EVENT)  # type: ignore[attr-defined]
            try:
                self.proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)
        self._out.close()


@pytest.fixture
def servers() -> Iterator[list[ServerProcess]]:
    started: list[ServerProcess] = []
    yield started
    for server in started:
        server.stop()


# -- criterion 1: the lock is held by another process ---------------------------------------------


@NOT_ON_WINDOWS
@pytest.mark.usefixtures("checkout_data_untouched")
def test_held_by_a_server_record_exit_5_the_words_and_nothing_reaches_the_robot(
    robot: FakeRobot,
    tmp_path: Path,
    lock_path: Path,
    processes: list[subprocess.Popen[str]],
    children: list[Child],
) -> None:
    """Criterion 1. Break: the lock never taken, or taken after the first connection."""
    holder = hold_instance(
        CHECKOUT_DATA, need_robot_lock=True, pid=4242, port=8123, robot_lock_path=lock_path
    )
    children.append(holder)
    assert holder.status == "held"
    out_dir = tmp_path / "out"
    code, text = run_tool(processes, lock_path, tool_args(robot, out_dir, *FAST))
    assert code == 5
    assert REFUSAL.format(pid=4242, port=8123) in text
    assert STOP_FIRST in text
    assert "Traceback" not in text
    nothing_received(robot)
    assert files_below(out_dir) == []  # no diagnostics file or folder


@NOT_ON_WINDOWS
@pytest.mark.usefixtures("checkout_data_untouched")
def test_held_by_a_running_dashboard_server_of_this_checkout_names_its_process_and_port(
    robot: FakeRobot,
    tmp_path: Path,
    lock_path: Path,
    processes: list[subprocess.Popen[str]],
    servers: list[ServerProcess],
) -> None:
    """Criterion 1 against a real server (`python -m backend.api`, robot not simulated)."""
    server = ServerProcess(tmp_path, lock_path, CHECKOUT_DATA)
    servers.append(server)
    server.wait_running()
    out_dir = tmp_path / "out"
    code, text = run_tool(processes, lock_path, tool_args(robot, out_dir, *FAST))
    assert code == 5
    assert STOP_FIRST in text
    # Linux: the pid the server writes is Popen's; on Windows a launcher makes them differ.
    assert REFUSAL.format(pid=server.proc.pid, port=server.port) in text
    nothing_received(robot)
    assert files_below(out_dir) == []
    assert server.proc.poll() is None  # the server was not disturbed


@NOT_ON_WINDOWS
@pytest.mark.usefixtures("checkout_data_untouched")
def test_held_by_another_process_with_no_server_file_exits_5_and_says_process_0_port_0(
    robot: FakeRobot,
    tmp_path: Path,
    lock_path: Path,
    processes: list[subprocess.Popen[str]],
    children: list[Child],
) -> None:
    """Criterion 1; the holder is another checkout or another preflight (no server.json here).

    QUESTION for the architect: the specification does not say what the words give for an unknown
    holder. The tool prints "process 0, port 0" (`session.md` 3: pid 0 means "not known"). This
    test pins what is printed today.
    """
    holder = hold_file_lock(lock_path)
    children.append(holder)
    assert holder.status == "held"
    out_dir = tmp_path / "out"
    code, text = run_tool(processes, lock_path, tool_args(robot, out_dir, *FAST))
    assert code == 5
    assert REFUSAL.format(pid=0, port=0) in text
    assert STOP_FIRST in text
    nothing_received(robot)
    assert files_below(out_dir) == []


@NOT_ON_WINDOWS
def test_a_lock_whose_holder_was_killed_is_stale_and_the_tool_runs(
    robot: FakeRobot,
    tmp_path: Path,
    lock_path: Path,
    processes: list[subprocess.Popen[str]],
) -> None:
    """The holder is killed (no release code runs); the system frees the lock; the tool runs."""
    holder = hold_file_lock(lock_path)
    assert holder.status == "held"
    holder.kill()
    assert lock_path.exists()  # the file is still there; only its holder is gone
    out_dir = tmp_path / "out"
    code, text = run_tool(processes, lock_path, tool_args(robot, out_dir, *FAST))
    assert code == 0, text
    assert len(list(out_dir.glob("preflight-*.zip"))) == 1
    assert robot.snapshot().connections_total["dashboard"] >= 1


@NOT_ON_WINDOWS
def test_two_preflights_at_once_exactly_one_runs_and_the_first_is_not_disturbed(
    robot: FakeRobot,
    tmp_path: Path,
    lock_path: Path,
    processes: list[subprocess.Popen[str]],
) -> None:
    """Criterion 1 between two copies of the tool."""
    first = start_tool(
        processes, lock_path, tool_args(robot, tmp_path / "one", "--capture-seconds", "6",
                                        "--skip-multi-connection")
    )  # fmt: skip
    wait_until(lambda: feedback_open(robot), 30.0, "the first preflight capturing feedback")
    seen = robot.snapshot().connections_total
    code, text = run_tool(processes, lock_path, tool_args(robot, tmp_path / "two", *FAST))
    assert code == 5
    assert STOP_FIRST in text
    assert files_below(tmp_path / "two") == []
    assert first.poll() is None  # the first is still running
    assert robot.snapshot().connections_total == seen  # the second opened nothing
    code_first, text_first = finish(first)
    assert code_first == 0, text_first
    assert len(list((tmp_path / "one").glob("preflight-*.zip"))) == 1
    assert robot.snapshot().connections_total == {"dashboard": 1, "motion": 0, "feedback": 1}


# -- criterion 2: the lock is free when the tool has run, on each way out -------------------------


def a_server_starts_right_after(tmp_path: Path, lock: Path, children: list[Child]) -> None:
    """A holder of both server locks (as a server takes them) gets them at once."""
    holder = hold_instance(tmp_path / "next-server", need_robot_lock=True, robot_lock_path=lock)
    children.append(holder)
    assert holder.status == "held"
    holder.finish()


@NOT_ON_WINDOWS
def test_the_lock_is_free_after_a_pass_and_the_tool_ran_as_before(
    robot: FakeRobot,
    tmp_path: Path,
    lock_path: Path,
    processes: list[subprocess.Popen[str]],
    children: list[Child],
) -> None:
    """Criterion 2 (pass). The full run, with the lock free, is as without the lock."""
    out_dir = tmp_path / "out"
    code, text = run_tool(
        processes, lock_path, tool_args(robot, out_dir, "--capture-seconds", "0.5")
    )
    assert code == 0, text
    assert len(list(out_dir.glob("preflight-*.zip"))) == 1
    assert robot.snapshot().connections_total["dashboard"] >= 1
    assert lock_is_free(lock_path)
    a_server_starts_right_after(tmp_path, lock_path, children)


@NOT_ON_WINDOWS
def test_the_lock_is_free_after_a_failing_preflight(
    fake_robot_factory: FakeRobotFactory,
    tmp_path: Path,
    lock_path: Path,
    processes: list[subprocess.Popen[str]],
    children: list[Child],
) -> None:
    """Criterion 2 (fail). The fake reports robot type 5; the tool expects 3 and exits 1."""
    fake = fake_robot_factory(FakeRobotConfig(host="0.0.0.0", robot_type=5))
    code, text = run_tool(processes, lock_path, tool_args(fake, tmp_path / "out", *FAST))
    assert code == 1, text
    assert lock_is_free(lock_path)
    a_server_starts_right_after(tmp_path, lock_path, children)


@pytest.mark.skipif(not POSIX, reason="SIGINT is the POSIX Ctrl+C")
def test_the_lock_is_held_while_it_talks_and_free_after_ctrl_c_in_the_middle_of_a_run(
    robot: FakeRobot,
    tmp_path: Path,
    lock_path: Path,
    processes: list[subprocess.Popen[str]],
    children: list[Child],
) -> None:
    """Criterion 2 (Ctrl+C). Held while sockets are open, free after exit 130."""
    out_dir = tmp_path / "out"
    process = start_tool(processes, lock_path, tool_args(robot, out_dir, *LONG))
    wait_until(lambda: feedback_open(robot), 30.0, "the tool capturing feedback")
    assert not lock_is_free(lock_path)
    process.send_signal(signal.SIGINT)
    code, text = finish(process)
    assert code == 130, text
    assert "Traceback" not in text
    assert files_below(out_dir) == []
    wait_until(lambda: sum(robot.snapshot().connections_open.values()) == 0, 10.0, "sockets closed")
    assert lock_is_free(lock_path)
    a_server_starts_right_after(tmp_path, lock_path, children)


INTERNAL_ERROR = """
import sys
from backend.robot.transport import TextChannel
from backend.tools import preflight

real = TextChannel.request
calls = []

def request(self, command, **kwargs):
    calls.append(command)
    if len(calls) == 3:
        raise RuntimeError("boom")
    return real(self, command, **kwargs)

TextChannel.request = request
sys.exit(preflight.main(sys.argv[1:]))
"""


@NOT_ON_WINDOWS
def test_the_lock_is_free_after_an_internal_error(
    robot: FakeRobot,
    tmp_path: Path,
    lock_path: Path,
    processes: list[subprocess.Popen[str]],
    children: list[Child],
) -> None:
    """Criterion 2 (internal error): a fault injected in the transport of the subprocess."""
    code, text = run_script(
        processes, lock_path, INTERNAL_ERROR, tool_args(robot, tmp_path / "out", *FAST)
    )
    assert code == 70, text
    assert "Traceback" not in text
    assert lock_is_free(lock_path)
    a_server_starts_right_after(tmp_path, lock_path, children)


@NOT_ON_WINDOWS
@pytest.mark.parametrize("way", ["pass", "fail", "ctrl_c", "internal_error"])
def test_main_gives_the_lock_back_on_each_way_out_even_inside_a_process_that_goes_on(
    fake_robot_factory: FakeRobotFactory,
    tmp_path: Path,
    lock_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    way: str,
) -> None:
    """Criterion 2 where it can be seen: when `main` returns and the process lives on.

    A process that ends frees its locks whatever the tool did, so the subprocess tests above
    cannot tell a release from none. Break: the lock never released (these four fail).
    """
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(lock_path))
    fake = fake_robot_factory(FakeRobotConfig(host="0.0.0.0", robot_type=5 if way == "fail" else 3))
    if way in ("ctrl_c", "internal_error"):
        real_request = TextChannel.request
        calls: list[str] = []

        def request(self: TextChannel, command: str, **kwargs: Any) -> str:
            calls.append(command)
            if len(calls) == 3:
                raise KeyboardInterrupt if way == "ctrl_c" else RuntimeError("boom")
            return real_request(self, command, **kwargs)

        monkeypatch.setattr(TextChannel, "request", request)
    code, text, _ = run_main(tool_args(fake, tmp_path / "out", *FAST))
    assert code == {"pass": 0, "fail": 1, "ctrl_c": 130, "internal_error": 70}[way], text
    assert lock_is_free(lock_path)


def test_main_refuses_in_process_with_the_lock_held_and_leaves_it_to_its_holder(
    fake_robot_factory: FakeRobotFactory,
    tmp_path: Path,
    lock_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refusal gives nothing away that is not its own: the holder keeps the lock."""
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(lock_path))
    fake = fake_robot_factory(FakeRobotConfig(host="0.0.0.0"))
    holder = FileLock(lock_path)
    assert holder.acquire()
    try:
        code, text, _ = run_main(tool_args(fake, tmp_path / "out", *FAST))
        assert code == 5, text
        assert not lock_is_free(lock_path)
    finally:
        holder.release()
    nothing_received(fake)


# -- criterion 3: a server started during a run is refused ----------------------------------------


@NOT_ON_WINDOWS
def test_a_server_started_while_preflight_runs_is_refused_and_starts_after_it(
    robot: FakeRobot,
    tmp_path: Path,
    lock_path: Path,
    processes: list[subprocess.Popen[str]],
    servers: list[ServerProcess],
) -> None:
    """Criterion 3: the server's own exit code 5 and its "already running" words."""
    tool = start_tool(processes, lock_path, tool_args(robot, tmp_path / "out", *LONG))
    wait_until(lambda: feedback_open(robot), 30.0, "the tool capturing feedback")
    refused = ServerProcess(tmp_path, lock_path, tmp_path / "data-a")
    servers.append(refused)
    assert refused.proc.wait(timeout=30) == 5
    assert "already running" in refused.output()
    assert tool.poll() is None  # the preflight was not disturbed
    if POSIX:
        tool.send_signal(signal.SIGINT)
    else:
        tool.kill()
    finish(tool)
    later = ServerProcess(tmp_path, lock_path, tmp_path / "data-b")
    servers.append(later)
    later.wait_running()  # a server starts right after


# -- criterion 4: a loopback host takes no lock ---------------------------------------------------


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "127.0.0.2", "::1"])
def test_a_loopback_host_takes_no_lock_and_runs_although_the_lock_is_held(
    fake_robot_factory: FakeRobotFactory,
    tmp_path: Path,
    lock_path: Path,
    processes: list[subprocess.Popen[str]],
    children: list[Child],
    host: str,
) -> None:
    """Criterion 4. Break: the lock is taken for every host (the run would exit 5)."""
    listen = "127.0.0.1" if host == "localhost" else host
    if host == "::1" and not socket.has_ipv6:
        pytest.skip("no IPv6 on this machine")
    try:
        fake = fake_robot_factory(FakeRobotConfig(host=listen))
    except OSError as error:
        pytest.skip(f"the fake robot cannot listen on {listen}: {error}")
    holder = hold_file_lock(lock_path)
    children.append(holder)
    assert holder.status == "held"
    out_dir = tmp_path / "out"
    code, text = run_tool(processes, lock_path, tool_args(fake, out_dir, *FAST, host=host))
    assert code == 0, text
    assert len(list(out_dir.glob("preflight-*.zip"))) == 1
    assert fake.snapshot().connections_total["dashboard"] >= 1
    assert not lock_is_free(lock_path)  # still the other process's, untouched


def test_a_host_name_that_is_not_localhost_is_not_a_loopback_address_and_takes_the_lock(
    fake_robot_factory: FakeRobotFactory,
    tmp_path: Path,
    lock_path: Path,
    processes: list[subprocess.Popen[str]],
    children: list[Child],
) -> None:
    """The rule lists addresses of 127.0.0.0/8, `localhost` and `::1`: no other name.

    QUESTION for the architect: a name that resolves to loopback (here `robothost`, made with
    `HOSTALIASES`) is not in the list, so the lock is taken and, held, the tool exits 5. The
    specification does not say how a name is judged; this test pins that reading.
    """
    if not sys.platform.startswith("linux"):
        pytest.skip("the name is made with HOSTALIASES, which only glibc reads")
    aliases = tmp_path / "aliases"
    aliases.write_text("robothost localhost\n", encoding="utf-8")
    fake = fake_robot_factory(FakeRobotConfig(host="127.0.0.1"))
    holder = hold_file_lock(lock_path)
    children.append(holder)
    assert holder.status == "held"
    args = tool_args(fake, tmp_path / "out", *FAST, host="robothost")
    command = [sys.executable, "-m", "backend.tools.preflight", *args]
    process = start(processes, command, lock_path, {"HOSTALIASES": str(aliases)})
    code, text = finish(process)
    assert code == 5, text
    nothing_received(fake)


# -- invalid options, and the Python check, come before the lock ----------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        ["--capture-seconds", "99"],
        ["--dashboard-port", "30003"],
        ["--dashboard-port", "29999", "--feedback-port", "29999"],
        ["--label", "no spaces"],
        ["--no-such-option"],
    ],
)
def test_invalid_options_exit_2_without_touching_the_lock(
    tmp_path: Path,
    lock_path: Path,
    processes: list[subprocess.Popen[str]],
    children: list[Child],
    bad: list[str],
) -> None:
    """Free lock: exit 2 and no lock file made. Held lock: still exit 2, not 5."""
    args = ["--host", "192.0.2.1", "--out", str(tmp_path / "out"), *bad]
    code, text = run_tool(processes, lock_path, args)
    assert code == 2, text
    assert not lock_path.exists()
    holder = hold_file_lock(lock_path)
    children.append(holder)
    assert holder.status == "held"
    code, text = run_tool(processes, lock_path, args)
    assert code == 2, text
    assert "already running" not in text
    assert files_below(tmp_path / "out") == []


OLD_PYTHON = """
import collections, sys
from backend.tools import preflight
sys.version_info = collections.namedtuple(
    "old", "major minor micro releaselevel serial")(3, 13, 5, "final", 0)
sys.exit(preflight.main(sys.argv[1:]))
"""


@NOT_ON_WINDOWS
def test_the_python_version_check_still_comes_first_even_with_the_lock_held(
    robot: FakeRobot,
    tmp_path: Path,
    lock_path: Path,
    processes: list[subprocess.Popen[str]],
    children: list[Child],
) -> None:
    """Exit 3 and its words, not 5; no connection; free lock: no lock file made."""
    args = tool_args(robot, tmp_path / "out", *FAST)
    code, text = run_script(processes, lock_path, OLD_PYTHON, args)
    assert code == 3
    assert text.startswith("This tool needs Python 3.14. Found ")
    assert not lock_path.exists()
    holder = hold_file_lock(lock_path)
    children.append(holder)
    code, text = run_script(processes, lock_path, OLD_PYTHON, args)
    assert code == 3
    assert text.startswith("This tool needs Python 3.14. Found ")
    nothing_received(robot)
    assert files_below(tmp_path / "out") == []


# -- criterion 6: the imports ---------------------------------------------------------------------

TOOLS = REPO_ROOT / "backend" / "tools"
LOCK_MODULES = {"backend.core.platform_support", "backend.session.instance_lock"}
ORDINARY = (
    "backend.robot",
    "backend.tools.preflight",
    "backend.tools.preflight_checks",
    "backend.tools.preflight_report",
    "backend.tools.rotation",
)


def imports_of(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{path.name}: a relative import"
            found.add(node.module or "")
    return found


def test_preflight_imports_the_standard_library_plus_exactly_the_two_lock_modules() -> None:
    """Criterion 6: the exact set (the layering test would allow any `backend.*` module)."""
    extras: dict[str, set[str]] = {}
    for path in [*sorted(TOOLS.glob("preflight*.py")), TOOLS / "rotation.py"]:
        extra: set[str] = set()
        for name in imports_of(path):
            top = name.split(".")[0]
            if top in sys.stdlib_module_names or top == "__future__":
                continue
            assert top == "backend", f"{path.name} imports the third-party module {name}"
            if name != "backend" and not any(
                name == a or name.startswith(a + ".") for a in ORDINARY
            ):
                extra.add(name)
        extras[path.name] = extra
    assert extras.pop("preflight.py") == LOCK_MODULES
    assert all(extra == set() for extra in extras.values()), extras
