"""`python -m backend.tools.suspend_server` (`tools.md` 10, BOARD.md rulings 106 and 115(a), (b)):
its refusals, ranges, printed lines and exit codes, and THE property: the process it froze is
never left frozen.

The "server" here is a child process that holds the checkout lock of the data directory, writes
`server.json` with its own pid (as the server does), answers `GET /api/v1/health` with an
`instance_id` from a thread of its own (frozen with the rest of the process) and stamps the time
into a file every few milliseconds, so a freeze shows as a gap in the stamps. The tool runs as a
real subprocess (exceptions: the failing release, below). The tool sends nothing to any robot; no
robot is configured on a reachable port.

The stand-in's health endpoint can be made to answer another `instance_id`, never to answer, or
to be on a port nobody listens on, for the identity check (ruling 115(b)).

The failing release (`resume_process` raising) cannot be provoked in a child process without
touching it, so those two tests call the tool's `main` in this process, on the main thread (the
tool installs signal handlers, which only the main thread may), with the name `resume_process`
replaced in the tool's module (and in `platform_support`) by a function that raises. The child
process is resumed and killed in a `finally` whatever happens.

The test the tool exists for (a server frozen during a jog) is in
`tests/faults/test_suspend_during_jog.py`.
"""

from __future__ import annotations

import contextlib
import itertools
import os
import select
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from backend.core import platform_support
from backend.tools import suspend_server
from tests.childproc import REPO_ROOT, Child, hold_file_lock
from tests.coreutil import config_document, robot_entry, write_config
from tests.support import wait_until

POSIX = os.name == "posix"
REAL_RESUME = platform_support.resume_process  # before any test replaces it

SERVER = """
import http.server, json, os, socket, sys, threading, time
from pathlib import Path
from backend.session.instance_lock import InstanceLocks, ServerInfo
data, stamp_path, mode = sys.argv[1], sys.argv[2], sys.argv[3]
pid = int(sys.argv[4]) if len(sys.argv) > 4 else os.getpid()
locks = InstanceLocks(Path(data), need_robot_lock=False)
if locks.acquire() is not None:
    print("busy", flush=True)
    sys.exit(0)

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if mode == "hang":
            time.sleep(60)
        status = 500 if mode == "http500" else 200
        who = "someone-else" if mode == "other" else "stand-in"
        body = json.dumps({"instance_id": who}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass

if mode == "refuse":
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()  # nobody listens here
else:
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
locks.write_info(ServerInfo(pid=pid, host="127.0.0.1", port=port, sim=True,
    server_version="9.9.9", instance_id="stand-in", started_utc="2026-11-18T10:00:00Z"))

def stamp():
    with open(stamp_path, "a", encoding="utf-8") as out:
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


def longest_gap(path: Path, after_ns: int = 0) -> tuple[int, int, float]:
    """(start, end, length in s) of the longest gap between stamps taken at or after `after_ns`."""
    values = [v for v in stamps(path) if v >= after_ns]
    pairs = list(itertools.pairwise(values))
    if not pairs:
        return 0, 0, 0.0
    a, b = max(pairs, key=lambda p: p[1] - p[0])
    return a, b, (b - a) / 1e9


def longest_gap_s(path: Path, after_ns: int = 0) -> float:
    return longest_gap(path, after_ns)[2]


def frozen_now(path: Path, quiet_s: float = 0.1) -> bool:
    values = stamps(path)
    return bool(values) and values[-1] < time.perf_counter_ns() - int(quiet_s * 1e9)


def first_stamp_after(path: Path, at_ns: int) -> int | None:
    return next((v for v in stamps(path) if v > at_ns), None)


@dataclass
class Bench:
    tmp_path: Path
    data: Path
    config: Path
    stamp_file: Path
    children: list[Child] = field(default_factory=list)

    def start_server(self, mode: str = "ok", pid: int | None = None) -> Child:
        args = [str(self.data), str(self.stamp_file), mode]
        if pid is not None:
            args.append(str(pid))
        child = Child(SERVER, *args)
        self.children.append(child)
        assert child.status == "held", child.status
        wait_until(lambda: len(stamps(self.stamp_file)) > 3, 10.0, "the stand-in stamping")
        return child

    def tool(self, *args: str, stdout: int | None = None) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [sys.executable, "-m", "backend.tools.suspend_server", *args],
            cwd=REPO_ROOT,
            stdout=subprocess.PIPE if stdout is None else stdout,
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

    def args(self, after: float, for_s: float) -> list[str]:
        return ["--after", f"{after:g}", "--for", f"{for_s:g}", "--config", str(self.config)]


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
    # whatever happened, nothing stays frozen and nothing stays alive
    for child in rig.children:
        if POSIX and child.proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(child.proc.pid, signal.SIGCONT)
        child.kill()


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

    @property
    def texts(self) -> list[str]:
        return [t for _, t in self.seen]


@contextlib.contextmanager
def running_tool(bench: Bench, *args: str) -> Iterator[tuple[subprocess.Popen[str], Lines]]:
    """The tool with its lines read; always ended (a frozen server resumed by the bench)."""
    proc = bench.tool(*args)
    lines = Lines(proc)
    try:
        yield proc, lines
    finally:
        _kill_group(proc)
        proc.wait(timeout=5)
        lines.close()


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
        ["--after", "0", "--for", "4.01"],
        ["--after", "0", "--for", "4.5"],
        ["--after", "0", "--for", "5"],
        ["--after", "0", "--for", "10"],
        ["--after", "0", "--for", "10.1"],
        ["--after", "0", "--for", "inf"],
    ],
    ids=str,
)
def test_options_out_of_range_are_a_usage_error(bench: Bench, args: list[str]) -> None:
    """`--for` is at most 4 s (ruling 115(b)): a control socket silent for 5 s is closed. The
    refusal is made before any server is looked for (none is running here)."""
    code, out = bench.run(*args, "--config", str(bench.config))
    assert code == 2, out
    assert "usage:" in out, out
    assert "No dashboard server" not in out, out


@pytest.mark.serial  # d: suspends the server process; measures the length of the freeze
def test_for_4_is_accepted_and_the_server_runs_again_after_4_s(bench: Bench) -> None:
    bench.start_server()
    t0 = time.perf_counter_ns()
    code, out = bench.run(*bench.args(0.0, 4.0), timeout_s=30.0)
    assert code == 0, out
    assert "usage:" not in out, out
    lines = out.strip().splitlines()
    assert lines[-1].startswith("RUNNING AGAIN after "), lines
    seconds = float(lines[-1].removeprefix("RUNNING AGAIN after ").removesuffix(" s"))
    assert 3.95 <= seconds <= 4.3, seconds
    wait_until(lambda: not frozen_now(bench.stamp_file), 3.0, "the server runs again")
    assert 3.9 <= longest_gap_s(bench.stamp_file, t0) <= 4.3


def test_a_configuration_that_does_not_load_is_exit_4(bench: Bench) -> None:
    broken = bench.tmp_path / "broken.yaml"
    broken.write_text("config_version: 1\nrobots: []\n", encoding="utf-8")
    code, out = bench.run("--after", "0", "--for", "0.5", "--config", str(broken))
    assert code == 4, out
    assert out.strip(), "the problem was not said"
    assert "No dashboard server" not in out, out


def test_no_server_running_is_said_and_exit_1(bench: Bench) -> None:
    code, out = bench.run("--after", "0", "--for", "0.5", "--config", str(bench.config))
    assert code == 1, out
    assert "No dashboard server is running. Start the dashboard first." in out, out


# -- the identity check (ruling 115(b)) ---------------------------------------------------------

NOT_THAT_SERVER = (
    "The dashboard server named in data/state/server.json does not answer as that server. "
    "Nothing was changed."
)


@pytest.mark.parametrize(
    ("mode", "least_s", "most_s"),
    [
        ("other", 0.0, 2.0),  # answers with another instance_id than server.json's
        ("http500", 0.0, 2.0),  # answers, but not 200
        ("refuse", 0.0, 2.0),  # the port refuses (nobody listens)
        ("hang", 1.8, 4.5),  # accepts and never answers: given up after 2 s
    ],
)
def test_a_server_that_does_not_answer_as_the_one_in_server_json_is_refused_and_nothing_is_frozen(
    bench: Bench, mode: str, least_s: float, most_s: float
) -> None:
    child = bench.start_server(mode)
    t0 = time.perf_counter_ns()
    started = time.perf_counter()
    code, out = bench.run(*bench.args(0.0, 0.5))
    took_s = time.perf_counter() - started
    assert code == 1, out
    assert out.strip() == NOT_THAT_SERVER, out
    assert "Freezing" not in out, out
    assert "FROZEN" not in out, out
    assert least_s <= took_s <= most_s + 2.0, took_s  # python's start-up is in `took_s`
    # nothing was frozen: the stamps show no gap
    time.sleep(0.15)
    assert longest_gap_s(bench.stamp_file, t0) < 0.2, longest_gap_s(bench.stamp_file, t0)
    assert child.proc.poll() is None


@pytest.mark.skipif(not POSIX, reason="a pid that is gone is found by the POSIX path")
def test_a_server_process_that_cannot_be_frozen_is_said_and_nothing_changes(bench: Bench) -> None:
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait(timeout=10)
    child = bench.start_server("ok", pid=gone.pid)
    code, out = bench.run(*bench.args(0.0, 0.5))
    assert code == 1, out
    assert f"The server process (pid {gone.pid}) cannot be frozen:" in out, out
    assert "Nothing was changed." in out, out
    assert child.proc.poll() is None


@pytest.mark.skipif(not POSIX, reason="pid 0 is a process group only on POSIX")
def test_a_server_whose_pid_is_not_known_is_refused_and_nothing_is_frozen(bench: Bench) -> None:
    """`server.json` names pid 0 ("not known", `session.md` 3) but the server answers as itself.
    The tool must not signal pid 0 (on POSIX that is its own process group): it says the process
    cannot be frozen and exits 1."""
    child = bench.start_server("ok", pid=0)
    t0 = time.perf_counter_ns()
    code, out = bench.run(*bench.args(0.0, 0.5), timeout_s=10.0)
    assert code == 1, out
    assert "The server process cannot be frozen: its process id is not known" in out, out
    assert "Nothing was changed." in out, out
    time.sleep(0.15)
    assert longest_gap_s(bench.stamp_file, t0) < 0.2
    assert child.proc.poll() is None


# -- the order of the refusals (tools.md 10) ----------------------------------------------------


def test_the_options_are_refused_before_the_configuration_and_the_server(bench: Bench) -> None:
    broken = bench.tmp_path / "broken.yaml"
    broken.write_text("config_version: 1\nrobots: []\n", encoding="utf-8")
    code, out = bench.run("--after", "0", "--for", "9", "--config", str(broken))
    assert code == 2, out  # not 4, not 1


def test_the_configuration_is_refused_before_the_server_is_looked_for(bench: Bench) -> None:
    bench.start_server("ok")
    broken = bench.tmp_path / "broken.yaml"
    broken.write_text("config_version: 1\nrobots: []\n", encoding="utf-8")
    code, out = bench.run("--after", "0", "--for", "0.5", "--config", str(broken))
    assert code == 4, out


@pytest.mark.skipif(not POSIX, reason="a pid that is gone is found by the POSIX path")
def test_the_identity_is_refused_before_the_process_is_opened(bench: Bench) -> None:
    """Both rules are broken: the process is gone and the server does not answer as itself. The
    message is the identity's (rule 3 of the table), not the process's (rule 5)."""
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait(timeout=10)
    bench.start_server("other", pid=gone.pid)
    code, out = bench.run(*bench.args(0.0, 0.5))
    assert code == 1, out
    assert out.strip() == NOT_THAT_SERVER, out


@pytest.mark.skipif(not POSIX, reason="pid 0 is a process group only on POSIX")
def test_an_unknown_process_id_is_said_before_the_identity_is_asked(bench: Bench) -> None:
    """The lock is held but `server.json` is not there: no pid, no port, no `instance_id`. The
    table of `tools.md` 10 puts the process id first: with no file there is no port to ask
    either, and "its process id is not known" tells the operator what is wrong, where the
    identity's message would only say that something is."""
    holder = hold_file_lock(bench.data / "state" / "server.lock")
    bench.children.append(holder)
    assert holder.status == "held"
    code, out = bench.run(*bench.args(0.0, 0.5), timeout_s=10.0)
    assert code == 1, out
    assert out.strip() == (
        "The server process cannot be frozen: its process id is not known "
        "(data/state/server.json cannot be read). Nothing was changed."
    ), out


# -- the run ------------------------------------------------------------------------------------


@pytest.mark.serial  # d: suspends the server process; measures the length of the freeze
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


@pytest.mark.serial  # d: suspends the server process; measures when the server runs again
@pytest.mark.parametrize("for_s", [0.5, 1.5, 3.0])
def test_the_timed_release_is_on_time(bench: Bench, for_s: float) -> None:
    """THE release happens within 0.3 s of `--for`: the stand-in's stamps stop for `for_s` and
    not more than 0.3 s longer."""
    bench.start_server()
    t0 = time.perf_counter_ns()
    code, out = bench.run(*bench.args(0.1, for_s))
    assert code == 0, out
    wait_until(lambda: not frozen_now(bench.stamp_file), 3.0, "the server runs again")
    gap = longest_gap_s(bench.stamp_file, t0)
    assert for_s - 0.05 <= gap <= for_s + 0.3, gap


@pytest.mark.serial  # d: suspends the server process; measures when the server runs again
@pytest.mark.skipif(not POSIX, reason="Ctrl+C is sent as SIGINT")
def test_ctrl_c_before_the_freeze_changes_nothing(bench: Bench) -> None:
    bench.start_server()
    t0 = time.perf_counter_ns()
    with running_tool(bench, *bench.args(5.0, 1.0)) as (proc, lines):
        wait_until(lambda: bool(lines.seen), 10.0, "the first line")
        os.kill(proc.pid, signal.SIGINT)
        assert proc.wait(timeout=5) == 130
    time.sleep(0.1)
    assert "FROZEN" not in lines.texts, lines.texts
    assert "Interrupted. Nothing was changed." in lines.texts, lines.texts
    assert longest_gap_s(bench.stamp_file, t0) < 0.2


@pytest.mark.serial  # d: suspends the server process; measures when the server runs again
@pytest.mark.skipif(not POSIX, reason="Ctrl+C is sent as SIGINT")
@pytest.mark.parametrize(
    "gap_s",
    [None, 0.0, 0.005, 0.01, 0.03],
    ids=["once", "twice0", "twice5", "twice10", "twice30"],
)
def test_ctrl_c_during_the_freeze_lets_the_server_run_again_at_once_whatever_follows(
    bench: Bench, gap_s: float | None
) -> None:
    """Ctrl+C once, and twice in quick succession, while frozen for the longest time (4 s): the
    server runs again at once (not at 4 s), the tool prints `RUNNING AGAIN` and then
    `Interrupted.` and exits 130 (once only). A second Ctrl+C changes nothing."""
    bench.start_server()
    with running_tool(bench, *bench.args(0.0, 4.0)) as (proc, lines):
        lines.wait("FROZEN")
        wait_until(lambda: frozen_now(bench.stamp_file), 3.0, "the server frozen")
        time.sleep(0.3)
        sent_ns = time.perf_counter_ns()
        os.kill(proc.pid, signal.SIGINT)
        if gap_s is not None:
            time.sleep(gap_s)
            with contextlib.suppress(ProcessLookupError):
                os.kill(proc.pid, signal.SIGINT)
        code = proc.wait(timeout=6)
        time.sleep(0.1)
        # A second Ctrl+C that arrives while the tool is already ending (it has printed everything,
        # the interpreter is shutting down) ends the process by the signal itself: -2 here, which
        # a shell reports as 130. Either way the lines below must all have been printed.
        assert code in (130, -signal.SIGINT), (code, lines.texts)
    texts = lines.texts
    assert [t for t in texts if t.startswith("RUNNING AGAIN after ")], texts
    assert texts[-2].startswith("RUNNING AGAIN after "), texts
    assert texts[-1] == "Interrupted.", texts
    assert texts.count("Interrupted.") == 1, texts
    resumed = first_stamp_after(bench.stamp_file, sent_ns)
    assert resumed is not None, "the server never ran again"
    assert (resumed - sent_ns) / 1e9 < 0.4, (resumed - sent_ns) / 1e9
    seconds = float(texts[-2].removeprefix("RUNNING AGAIN after ").removesuffix(" s"))
    assert 0.25 <= seconds <= 1.2, seconds
    wait_until(lambda: not frozen_now(bench.stamp_file), 3.0, "the server runs on")


@pytest.mark.serial  # d: suspends the server process; measures when the server runs again
@pytest.mark.skipif(not POSIX, reason="SIGTERM and SIGHUP are POSIX signals")
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP] if POSIX else [], ids=str)
def test_a_request_to_end_the_tool_while_frozen_releases_the_server_first(
    bench: Bench, sig: signal.Signals
) -> None:
    bench.start_server()
    with running_tool(bench, *bench.args(0.0, 4.0)) as (proc, lines):
        lines.wait("FROZEN")
        wait_until(lambda: frozen_now(bench.stamp_file), 3.0, "the server frozen")
        time.sleep(0.3)
        sent_ns = time.perf_counter_ns()
        os.kill(proc.pid, sig)
        code = proc.wait(timeout=6)
    texts = lines.texts
    assert code == 130, (code, texts)
    assert texts[-2].startswith("RUNNING AGAIN after "), texts
    assert texts[-1] == "Interrupted.", texts
    resumed = first_stamp_after(bench.stamp_file, sent_ns)
    assert resumed is not None, "the server never ran again"
    assert (resumed - sent_ns) / 1e9 < 0.4, (resumed - sent_ns) / 1e9
    wait_until(lambda: not frozen_now(bench.stamp_file), 3.0, "the server runs on")


@pytest.mark.skipif(not POSIX, reason="SIGTERM and SIGHUP are POSIX signals")
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP] if POSIX else [], ids=str)
def test_a_request_to_end_the_tool_before_the_freeze_is_handled_by_the_default_and_freezes_nothing(
    bench: Bench, sig: signal.Signals
) -> None:
    """Before the freeze the handlers are not installed: the tool ends as the system ends it, and
    there is nothing to release (the release thread is cancelled or never armed)."""
    bench.start_server()
    t0 = time.perf_counter_ns()
    with running_tool(bench, *bench.args(30.0, 1.0)) as (proc, lines):
        wait_until(lambda: bool(lines.seen), 10.0, "the first line")
        os.kill(proc.pid, sig)
        proc.wait(timeout=5)
    assert "FROZEN" not in lines.texts
    time.sleep(0.1)
    assert longest_gap_s(bench.stamp_file, t0) < 0.2


# -- a console that blocks ----------------------------------------------------------------------


def _blocked_console(pid: int, after: float, for_s: float) -> tuple[int, int]:
    """A pipe of one page (4096 bytes) that nobody reads, filled so that the tool's first line
    fits and the next write (`FROZEN`) blocks. Returns (read end, write end); needs Linux."""
    import fcntl  # noqa: PLC0415 - POSIX only

    first = (
        f"Freezing the dashboard server (pid {pid}) in {after:g} s for {for_s:g} s. "
        "Ctrl+C cancels.\n"
    )
    read_fd, write_fd = os.pipe()
    fcntl.fcntl(write_fd, fcntl.F_SETPIPE_SZ, 4096)
    os.write(write_fd, b"." * (4096 - len(first) - 3))  # 3 bytes left: "FROZEN\n" cannot fit
    return read_fd, write_fd


def _drain(read_fd: int, timeout_s: float = 10.0) -> str:
    chunks: list[bytes] = []
    deadline = time.perf_counter() + timeout_s
    while True:
        left_s = deadline - time.perf_counter()
        assert left_s > 0, "the tool's output did not end"
        ready, _, _ = select.select([read_fd], [], [], left_s)
        if not ready:
            continue
        data = os.read(read_fd, 65536)
        if not data:
            return b"".join(chunks).decode("utf-8", "replace")
        chunks.append(data)


@pytest.mark.serial  # d: suspends the server process; measures when the server runs again
@pytest.mark.skipif(
    not POSIX or not hasattr(__import__("fcntl"), "F_SETPIPE_SZ"),
    reason="needs a pipe of a chosen size (Linux)",
)
@pytest.mark.parametrize("how", ["timed", "sigint"])
def test_a_console_that_blocks_cannot_keep_the_server_frozen(bench: Bench, how: str) -> None:
    """The tool's standard output is a pipe nobody reads, full: the write of `FROZEN` blocks. The
    server still runs again on time (`timed`), or at once on Ctrl+C (`sigint`) while the tool is
    still stuck in that write; when the pipe is read at last, the tool ends with its lines."""
    child = bench.start_server()
    after, for_s = 0.3, 1.5
    read_fd, write_fd = _blocked_console(child.proc.pid, after, for_s)
    t0 = time.perf_counter_ns()
    proc = bench.tool(*bench.args(after, for_s), stdout=write_fd)
    os.close(write_fd)
    try:
        wait_until(lambda: frozen_now(bench.stamp_file), 5.0, "the server frozen")
        if how == "sigint":
            time.sleep(0.2)
            sent_ns = time.perf_counter_ns()
            os.kill(proc.pid, signal.SIGINT)
            wait_until(lambda: not frozen_now(bench.stamp_file), 3.0, "released at once")
            resumed = first_stamp_after(bench.stamp_file, sent_ns)
            assert resumed is not None
            assert (resumed - sent_ns) / 1e9 < 0.4
        else:
            wait_until(lambda: not frozen_now(bench.stamp_file), for_s + 1.0, "released on time")
            _start, _end, gap = longest_gap(bench.stamp_file, t0)
            assert for_s - 0.05 <= gap <= for_s + 0.3, gap
        time.sleep(0.3)
        assert proc.poll() is None, "the tool was not blocked on its console: the test is vacuous"
        text = _drain(read_fd)
        assert proc.wait(timeout=10) == (130 if how == "sigint" else 0), text
    finally:
        _kill_group(proc)
        proc.wait(timeout=5)
        os.close(read_fd)
    assert "FROZEN" in text, text
    assert "RUNNING AGAIN after " in text, text
    if how == "sigint":
        assert text.rstrip().endswith("Interrupted."), text


# -- the release is retried (in this process, see the module's docstring) ----------------------


class _FailingRelease:
    """`resume_process` that raises for `fail_for_s` after its first call, then really resumes."""

    def __init__(self, fail_for_s: float) -> None:
        self.fail_for_s = fail_for_s
        self.real = REAL_RESUME
        self.calls_s: list[float] = []

    def __call__(self, pid: int) -> None:
        now_s = time.perf_counter()
        self.calls_s.append(now_s)
        if now_s - self.calls_s[0] < self.fail_for_s:
            raise OSError("the stand-in refuses")
        self.real(pid)


@pytest.mark.serial  # d: suspends the server process; measures the retries
@pytest.mark.skipif(not POSIX, reason="the release is replaced on the POSIX path")
def test_a_release_that_fails_is_tried_again_every_0_2_s_until_it_succeeds(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    child = bench.start_server()
    flaky = _FailingRelease(fail_for_s=0.7)
    monkeypatch.setattr(suspend_server, "resume_process", flaky)
    monkeypatch.setattr(platform_support, "resume_process", flaky)
    t0 = time.perf_counter_ns()
    try:
        code = suspend_server.main(bench.args(0.1, 0.5))
    finally:
        flaky.real(child.proc.pid)  # whatever happened: not left frozen
    out = capsys.readouterr().out
    assert code == 0, out
    assert len(flaky.calls_s) == 5, flaky.calls_s  # at 0, 0.2, 0.4, 0.6 failing, 0.8 succeeding
    steps = [b - a for a, b in itertools.pairwise(flaky.calls_s)]
    assert all(0.15 <= s <= 0.35 for s in steps), steps
    lines = out.strip().splitlines()
    assert lines[-1].startswith("RUNNING AGAIN after "), lines
    assert "could not be let run again" not in out
    wait_until(lambda: not frozen_now(bench.stamp_file), 3.0, "the server runs again")
    assert 0.5 + 0.7 <= longest_gap_s(bench.stamp_file, t0) <= 0.5 + 0.8 + 0.3


@pytest.mark.serial  # d: suspends the server process; measures the 3 s
@pytest.mark.skipif(not POSIX, reason="the release is replaced on the POSIX path")
def test_a_release_that_fails_for_3_s_gives_the_message_and_exit_1(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    child = bench.start_server()
    always = _FailingRelease(fail_for_s=1e9)
    monkeypatch.setattr(suspend_server, "resume_process", always)
    monkeypatch.setattr(platform_support, "resume_process", always)
    started = time.perf_counter()
    try:
        code = suspend_server.main(bench.args(0.0, 0.5))
        took_s = time.perf_counter() - started
        assert frozen_now(bench.stamp_file, 0.5), "the server ran although the release failed"
    finally:
        REAL_RESUME(child.proc.pid)  # not left frozen by this test
    out = capsys.readouterr().out
    assert code == 1, out
    pid = child.proc.pid
    assert out.strip().splitlines()[-1] == (
        f"The server process (pid {pid}) could not be let run again: the stand-in refuses. "
        "Close the dashboard's window and start it again."
    ), out
    assert "RUNNING AGAIN" not in out
    assert 12 <= len(always.calls_s) <= 17, len(always.calls_s)  # every 0.2 s for 3 s
    assert 0.5 + 2.8 <= took_s <= 0.5 + 3.6, took_s
