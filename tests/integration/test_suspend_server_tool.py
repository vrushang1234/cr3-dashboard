"""`python -m backend.tools.suspend_server` (`tools.md` 10, BOARD.md ruling 106): its refusals,
ranges, printed lines and exit codes, and that the process it froze always runs again.

The "server" here is a child process that holds the checkout lock of the data directory, writes
`server.json` with its own pid (as the server does) and stamps the time into a file every few
milliseconds, so a freeze shows as a gap in the stamps. The tool runs as a real subprocess. The
tool sends nothing to any robot; no robot is configured on a reachable port.

The test the tool exists for (a server frozen during a jog) is in
`tests/faults/test_suspend_during_jog.py`.
"""

from __future__ import annotations

import contextlib
import itertools
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from tests.childproc import REPO_ROOT, Child, hold_file_lock
from tests.coreutil import config_document, robot_entry, write_config
from tests.support import wait_until

POSIX = os.name == "posix"

SERVER = """
import os, sys, threading, time
from pathlib import Path
from backend.session.instance_lock import InstanceLocks, ServerInfo
locks = InstanceLocks(Path(sys.argv[1]), need_robot_lock=False)
if locks.acquire() is not None:
    print("busy", flush=True)
    sys.exit(0)
locks.write_info(ServerInfo(pid=os.getpid(), host="127.0.0.1", port=8123, sim=True,
    server_version="9.9.9", instance_id="stand-in", started_utc="2026-11-18T10:00:00Z"))
def stamp():
    with open(sys.argv[2], "a", encoding="utf-8") as out:
        while True:
            out.write(f"{time.perf_counter_ns()}\\n")
            out.flush()
            time.sleep(0.005)
threading.Thread(target=stamp, daemon=True).start()
print("held", flush=True)
sys.stdin.read()
locks.release()
"""


def stamps(path: Path) -> list[int]:
    if not path.exists():
        return []
    return [int(x) for x in path.read_text(encoding="utf-8").split() if x.isdigit()]


def longest_gap_s(path: Path, after_ns: int = 0) -> float:
    values = [v for v in stamps(path) if v >= after_ns]
    gaps = [b - a for a, b in itertools.pairwise(values)]
    return max(gaps, default=0) / 1e9


@dataclass
class Bench:
    tmp_path: Path
    data: Path
    config: Path
    stamp_file: Path
    children: list[Child] = field(default_factory=list)

    def start_server(self) -> Child:
        child = Child(SERVER, str(self.data), str(self.stamp_file))
        self.children.append(child)
        assert child.status == "held", child.status
        wait_until(lambda: len(stamps(self.stamp_file)) > 3, 10.0, "the stand-in stamping")
        return child

    def tool(self, *args: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [sys.executable, "-m", "backend.tools.suspend_server", *args],
            cwd=REPO_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            # its own session: a signal it sends to a process group can never reach this one
            start_new_session=POSIX,
        )

    def run(self, *args: str, timeout_s: float = 20.0) -> tuple[int, str]:
        proc = self.tool(*args)
        try:
            out, _ = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            out, _ = proc.communicate(timeout=5)
            raise AssertionError(f"the tool did not end within {timeout_s} s: {out}") from None
        return proc.returncode, out


def _kill_group(proc: subprocess.Popen[str]) -> None:
    if POSIX:
        for sig in (signal.SIGCONT, signal.SIGKILL):
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, sig)
    else:
        proc.kill()


@pytest.fixture
def bench(tmp_path: Path) -> Iterator[Bench]:
    data = tmp_path / "data"
    (data / "state").mkdir(parents=True)
    # a robot on a port nobody listens on: the tool must never need it
    entry = robot_entry("r0", "127.0.0.1", address={"dashboard_port": 1})
    config = write_config(
        tmp_path / "config.yaml", config_document(robots=[entry], server={"data_dir": str(data)})
    )
    rig = Bench(tmp_path, data, config, tmp_path / "stamps.txt")
    yield rig
    for child in rig.children:
        if POSIX and child.proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(child.proc.pid, signal.SIGCONT)
        child.kill()


# -- options ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--after", "1"],
        ["--for", "1"],
        ["--after", "-0.1", "--for", "1"],
        ["--after", "60.1", "--for", "1"],
        ["--after", "nan", "--for", "1"],
        ["--after", "x", "--for", "1"],
        ["--after", "0", "--for", "0.49"],
        ["--after", "0", "--for", "10.1"],
        ["--after", "0", "--for", "inf"],
    ],
    ids=str,
)
def test_options_out_of_range_are_a_usage_error(bench: Bench, args: list[str]) -> None:
    code, out = bench.run(*args, "--config", str(bench.config))
    assert code == 2, out
    assert "usage:" in out, out


def test_a_configuration_that_does_not_load_is_exit_4(bench: Bench) -> None:
    broken = bench.tmp_path / "broken.yaml"
    broken.write_text("config_version: 1\nrobots: []\n", encoding="utf-8")
    code, out = bench.run("--after", "0", "--for", "0.5", "--config", str(broken))
    assert code == 4, out
    assert out.strip(), "the problem was not said"


def test_no_server_running_is_said_and_exit_1(bench: Bench) -> None:
    code, out = bench.run("--after", "0", "--for", "0.5", "--config", str(bench.config))
    assert code == 1, out
    assert "No dashboard server is running. Start the dashboard first." in out, out


@pytest.mark.skipif(not POSIX, reason="a pid that is gone is found by the POSIX path")
def test_a_server_process_that_cannot_be_frozen_is_said_and_nothing_changes(bench: Bench) -> None:
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait(timeout=10)
    script = SERVER.replace("pid=os.getpid()", f"pid={gone.pid}")
    child = Child(script, str(bench.data), str(bench.stamp_file))
    bench.children.append(child)
    assert child.status == "held"
    code, out = bench.run("--after", "0", "--for", "0.5", "--config", str(bench.config))
    assert code == 1, out
    assert f"The server process (pid {gone.pid}) cannot be frozen:" in out, out
    assert "Nothing was changed." in out, out


@pytest.mark.skipif(not POSIX, reason="pid 0 is a process group only on POSIX")
def test_a_server_whose_pid_is_not_known_is_refused_and_nothing_is_frozen(bench: Bench) -> None:
    """The checkout lock is held but `server.json` says nothing usable, so the holder's pid is 0
    ("not known", `session.md` 3). The tool must not signal pid 0 (on POSIX that is its own
    process group): it says the process cannot be frozen and exits 1."""
    holder = hold_file_lock(bench.data / "state" / "server.lock")
    bench.children.append(holder)
    assert holder.status == "held"
    code, out = bench.run(
        "--after", "0", "--for", "0.5", "--config", str(bench.config), timeout_s=10.0
    )
    assert code == 1, out
    assert "cannot be frozen" in out, out


# -- the run ------------------------------------------------------------------------------------


@pytest.mark.serial  # measures the length of the freeze
def test_the_server_is_frozen_for_the_time_and_runs_again(bench: Bench) -> None:
    child = bench.start_server()
    t0 = time.perf_counter_ns()
    code, out = bench.run("--after", "0.2", "--for", "0.8", "--config", str(bench.config))
    lines = out.strip().splitlines()
    assert code == 0, out
    pid = child.proc.pid
    assert (
        lines[0] == f"Freezing the dashboard server (pid {pid}) in 0.2 s for 0.8 s. Ctrl+C cancels."
    )
    assert lines[1] == "FROZEN", lines
    assert lines[2].startswith("RUNNING AGAIN after "), lines
    seconds = float(lines[2].removeprefix("RUNNING AGAIN after ").removesuffix(" s"))
    assert 0.78 <= seconds <= 1.0, seconds
    assert len(lines) == 3, lines
    wait_until(lambda: stamps(bench.stamp_file)[-1] > time.perf_counter_ns() - 0.2e9, 3.0, "runs")
    assert 0.7 <= longest_gap_s(bench.stamp_file, t0) <= 1.3, longest_gap_s(bench.stamp_file, t0)
    assert child.proc.poll() is None


@dataclass
class Lines:
    """The tool's output read line by line as it comes, with the time each line arrived."""

    proc: subprocess.Popen[str]
    seen: list[tuple[int, str]] = field(default_factory=list)
    thread: threading.Thread | None = None

    def __post_init__(self) -> None:
        self.thread = threading.Thread(target=self._read, daemon=True, name="tool-lines")
        self.thread.start()

    def close(self) -> None:
        """After the tool has ended: the reader has seen everything; close the pipe."""
        if self.thread is not None:
            self.thread.join(5.0)
        if self.proc.stdout is not None:
            self.proc.stdout.close()

    def _read(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self.seen.append((time.perf_counter_ns(), line.rstrip("\n")))

    def wait(self, text: str, timeout_s: float = 10.0) -> int:
        wait_until(lambda: any(t == text for _, t in self.seen), timeout_s, repr(text))
        return next(at for at, t in self.seen if t == text)


@pytest.mark.skipif(not POSIX, reason="Ctrl+C is sent as SIGINT")
def test_ctrl_c_before_the_freeze_changes_nothing(bench: Bench) -> None:
    bench.start_server()
    t0 = time.perf_counter_ns()
    proc = bench.tool("--after", "5", "--for", "1", "--config", str(bench.config))
    lines = Lines(proc)
    try:
        wait_until(lambda: bool(lines.seen), 10.0, "the first line")
        os.kill(proc.pid, signal.SIGINT)
        assert proc.wait(timeout=5) == 130
    finally:
        _kill_group(proc)
        proc.wait(timeout=5)
        lines.close()
    time.sleep(0.1)
    texts = [t for _, t in lines.seen]
    assert "FROZEN" not in texts, texts
    assert "Interrupted. Nothing was changed." in texts, texts
    assert longest_gap_s(bench.stamp_file, t0) < 0.2


@pytest.mark.serial  # measures the length of the freeze
@pytest.mark.skipif(not POSIX, reason="Ctrl+C is sent as SIGINT")
def test_ctrl_c_during_the_freeze_lets_the_server_run_again(bench: Bench) -> None:
    bench.start_server()
    proc = bench.tool("--after", "0", "--for", "8", "--config", str(bench.config))
    lines = Lines(proc)
    try:
        frozen_at = lines.wait("FROZEN")
        time.sleep(0.3)
        os.kill(proc.pid, signal.SIGINT)
        assert proc.wait(timeout=5) == 130
    finally:
        _kill_group(proc)
        proc.wait(timeout=5)
        lines.close()
    time.sleep(0.1)
    texts = [t for _, t in lines.seen]
    assert any(t.startswith("RUNNING AGAIN after ") for t in texts), texts
    assert texts[-1] == "Interrupted.", texts
    wait_until(
        lambda: stamps(bench.stamp_file)[-1] > time.perf_counter_ns() - 0.2e9,
        3.0,
        "the server runs again",
    )
    assert 0.25 <= longest_gap_s(bench.stamp_file, frozen_at - int(0.1e9)) <= 1.5
