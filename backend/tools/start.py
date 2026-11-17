"""Check, then run the dashboard server and watch over it: ``python -m backend.tools.start``.

Specified in ``docs/architecture/tools.md`` section 4.1. The server itself is
``python -m backend.api`` (section 4.2); this tool never sends anything to a robot.
"""

import argparse
import os
import re
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from collections.abc import Sequence
from pathlib import Path
from types import FrameType
from typing import Final

from backend.core.config import load_config, resolve_data_dir
from backend.core.errors import ConfigError
from backend.core.platform_support import FileLock, user_state_dir
from backend.session.instance_lock import ROBOT_LOCK_ENV
from backend.session.phase_lock import load_phase_lock
from backend.tools._common import (
    EXIT_CONFIG,
    EXIT_FAILED,
    EXIT_INTERNAL,
    EXIT_PORT_IN_USE,
    EXIT_RUNNING,
    EXIT_UI,
    REPOSITORY_ROOT,
    Runner,
    check_python,
    default_runner,
    guard,
    health_ok,
    in_repository_venv,
    port_free,
    run_capture,
    running_message,
    say,
    server_running,
)
from backend.tools.ui_build import build_problem

__all__ = ["main"]

HEALTH_POLL_PERIOD_S: Final = 0.25
HEALTH_POLL_LIMIT_S: Final = 20.0
RESTART_DELAY_S: Final = 2.0
RESTART_LIMIT: Final = 5
RESTART_WINDOW_S: Final = 600.0
CHILD_STOP_WAIT_S: Final = 6.0
# Exit codes of the server after which restarting would not help (tools.md 4.1).
NO_RESTART_CODES: Final = frozenset({0, 2, 3, 4, 5, 6, 130})


def _port(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a port number") from None
    if not 1 <= value <= 65535:
        raise argparse.ArgumentTypeError("must be from 1 to 65535")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m backend.tools.start",
        description="Check the installation, then run the dashboard server and watch over it.",
    )
    parser.add_argument("--sim", action="store_true", help="use simulated robots")
    parser.add_argument("--config", type=Path, default=None, metavar="PATH")
    parser.add_argument("--port", type=_port, default=None, metavar="N")
    parser.add_argument("--data-dir", type=Path, default=None, metavar="DIR")
    parser.add_argument("--ui-dir", type=Path, default=None, metavar="DIR")
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser")
    parser.add_argument("--no-restart", action="store_true", help="do not restart after a crash")
    return parser


def _robot_lock_free() -> bool:
    override = os.environ.get(ROBOT_LOCK_ENV)
    path = Path(override) if override else user_state_dir() / "cr3-dashboard" / "robot.lock"
    probe = FileLock(path)
    if probe.acquire():
        probe.release()
        return True
    return False


def _child_argv(options: argparse.Namespace) -> list[str]:
    argv = [sys.executable, "-m", "backend.api"]
    if options.sim:
        argv.append("--sim")
    for flag, value in (
        ("--config", options.config),
        ("--port", options.port),
        ("--data-dir", options.data_dir),
        ("--ui-dir", options.ui_dir),
    ):
        if value is not None:
            argv.extend([flag, str(value)])
    return argv


class _ChildProcess:
    """The default way to run the server: a child that shares this console.

    On Ctrl+C the child receives the same event and shuts itself down; this object only waits.
    On ``SIGTERM`` (not Windows) the signal is forwarded to the child first.
    """

    def __init__(self) -> None:
        self.stop_requested = False
        self._process: subprocess.Popen[bytes] | None = None

    def _forward_sigterm(self, _signum: int, _frame: FrameType | None) -> None:
        self.stop_requested = True
        process = self._process
        if process is not None and process.poll() is None:
            process.terminate()

    def __call__(self, argv: Sequence[str], cwd: Path | None) -> int:
        previous = None
        process = subprocess.Popen(list(argv), cwd=cwd)
        self._process = process
        if sys.platform != "win32" and threading.current_thread() is threading.main_thread():
            previous = signal.signal(signal.SIGTERM, self._forward_sigterm)
        try:
            try:
                return process.wait()
            except KeyboardInterrupt:
                self.stop_requested = True
                return self._wait_for_exit(process)
        finally:
            if previous is not None:
                signal.signal(signal.SIGTERM, previous)
            self._process = None

    @staticmethod
    def _wait_for_exit(process: subprocess.Popen[bytes]) -> int:
        try:
            return process.wait(timeout=CHILD_STOP_WAIT_S)
        except subprocess.TimeoutExpired:
            say("The server did not stop in time; ending it.")
            process.kill()
            process.wait()
            return 130


class _HealthWatcher:
    """Polls the server's health until it answers, then announces the address."""

    def __init__(self, port: int, *, open_browser: bool) -> None:
        self._port = port
        self._open_browser = open_browser
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="start-health", daemon=True)

    def begin(self) -> None:
        self._thread.start()

    def end(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)

    def _run(self) -> None:
        deadline = time.perf_counter() + HEALTH_POLL_LIMIT_S
        while not self._stop.is_set() and time.perf_counter() < deadline:
            if health_ok(self._port, 1.0):
                address = f"http://localhost:{self._port}"
                say(f"Dashboard: {address}")
                if self._open_browser:
                    webbrowser.open(address)
                return
            self._stop.wait(HEALTH_POLL_PERIOD_S)


def _start(argv: Sequence[str] | None, run: Runner | None) -> int:
    wrong = check_python()
    if wrong is not None:
        return wrong
    options = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    root = REPOSITORY_ROOT

    # T1 Python and environment
    if not in_repository_venv():
        say("Run scripts\\setup.bat first.")
        return EXIT_FAILED

    # T2 configuration
    config_path: Path = options.config if options.config is not None else root / "config.yaml"
    if options.config is None and options.sim and not config_path.exists():
        config_path = root / "config.example.yaml"
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        for problem in exc.problems:
            say(problem)
        say("Fix config.yaml, then start again.")
        return EXIT_CONFIG
    data_dir: Path = (
        options.data_dir if options.data_dir is not None else resolve_data_dir(config, root)
    )
    port: int = options.port if options.port is not None else config.server.port

    # T3 no other server
    info = server_running(data_dir)
    if info is not None:
        say(running_message(info))
        return EXIT_RUNNING
    if not options.sim and not _robot_lock_free():
        say(
            "Another dashboard on this PC is already connected to the robot. "
            "Close it before starting this one."
        )
        return EXIT_RUNNING

    # T4 port
    if not port_free(port):
        say(
            f"Port {port} is in use by another program. "
            "Close it, or set server.port in config.yaml."
        )
        return EXIT_PORT_IN_USE

    # T5 user interface build
    runner: Runner = run if run is not None else _ChildProcess()
    head_code, head_text = run_capture(default_runner, ["git", "rev-parse", "HEAD"], root)
    head = head_text.strip() if head_code == 0 else ""
    if not re.fullmatch(r"[0-9a-f]{40}", head):
        head = ""
    problem = build_problem(root, data_dir, ui_dir=options.ui_dir, head_commit=head or None)
    if problem is not None:
        say(
            "The user interface is missing or out of date. "
            "Run scripts\\update.bat (or scripts\\setup.bat)."
        )
        say(f"Detail: {problem}")
        return EXIT_UI

    # T6 phase lock
    lock = load_phase_lock(data_dir)
    if not lock.readable:
        say(f"[WARN] {lock.problem} Every robot will be locked. Run the phase tool to see why.")

    return _supervise(options, runner, port, root)


def _supervise(options: argparse.Namespace, runner: Runner, port: int, root: Path) -> int:
    child = _child_argv(options)
    restarts: list[float] = []
    first_launch = True
    while True:
        watcher = _HealthWatcher(port, open_browser=first_launch and not options.no_browser)
        watcher.begin()
        try:
            code = runner(child, root)
        finally:
            watcher.end()
        first_launch = False
        if code in NO_RESTART_CODES or getattr(runner, "stop_requested", False):
            return code
        now = time.perf_counter()
        restarts = [moment for moment in restarts if now - moment < RESTART_WINDOW_S]
        if options.no_restart:
            say(
                f"The dashboard server stopped unexpectedly (exit code {code}). "
                "It was not restarted."
            )
            return EXIT_INTERNAL
        if len(restarts) >= RESTART_LIMIT:
            say(
                f"The dashboard server stopped unexpectedly (exit code {code}) and keeps "
                "stopping. Not restarting again. See data/logs/server.jsonl."
            )
            return EXIT_INTERNAL
        restarts.append(now)
        say(
            f"The dashboard server stopped unexpectedly (exit code {code}). "
            f"Restarting ({len(restarts)} of {RESTART_LIMIT})."
        )
        time.sleep(RESTART_DELAY_S)


def main(argv: Sequence[str] | None = None, *, run: Runner | None = None) -> int:
    """Run ``start`` and return its exit code (``tools.md`` 1 and 4.1).

    ``run`` replaces the child process (the server): ``run(argv, root)`` with argv
    ``[python, "-m", "backend.api", ...]`` returns the child's exit code when it ends.
    The query of T5 for the checkout's HEAD always runs the real program.
    """
    return guard("start", lambda: _start(argv, run))


if __name__ == "__main__":
    raise SystemExit(main())
