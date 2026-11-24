"""The server process: ``python -m backend.api`` (``tools.md`` 4.2).

It can be run directly and so repeats every check that protects the robot. Exit codes: 0 or 130
after an orderly shutdown, 3 wrong Python, 4 configuration, 5 another server running, 6 port in
use, 70 any other failure.
"""

import argparse
import contextlib
import logging
import os
import socket
import sys
from collections.abc import Callable, Generator, Sequence
from pathlib import Path
from typing import Final

import uvicorn

from backend import __version__
from backend.api.app import WebContext, create_app
from backend.api.middleware import WS_MAX_FRAME_BYTES
from backend.api.runtime import RuntimeOptions, ServerRuntime
from backend.core.config import (
    AddressConfig,
    Config,
    load_config,
    resolve_data_dir,
    with_addresses,
)
from backend.core.errors import ConfigError, CoreError
from backend.core.logs import configure_logging
from backend.core.models import ROBOT_MODELS
from backend.core.platform_support import (
    configure_interpreter,
    install_exit_handlers,
    set_process_priority,
)
from backend.core.sim_process import SimProcess
from backend.session.instance_lock import InstanceLocks, ServerInfo
from backend.tools._common import (
    EXIT_CONFIG,
    EXIT_FAILED,
    EXIT_INTERNAL,
    EXIT_PORT_IN_USE,
    EXIT_RUNNING,
    REPOSITORY_ROOT,
    check_python,
    running_message,
    say,
)

__all__ = ["main"]

_log = logging.getLogger("cr3.api.main")

_CRASH_REASONS: Final = frozenset({"server_exit", "error"})  # exit 70; `start` restarts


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
        prog="python -m backend.api", description="Run the dashboard server."
    )
    parser.add_argument("--sim", action="store_true", help="start one fake robot per robot")
    parser.add_argument("--config", type=Path, default=None, metavar="PATH")
    parser.add_argument("--port", type=_port, default=None, metavar="N")
    parser.add_argument("--data-dir", type=Path, default=None, metavar="DIR")
    parser.add_argument("--ui-dir", type=Path, default=None, metavar="DIR")
    return parser


class _Server(uvicorn.Server):
    """A uvicorn server that leaves the signals to the dashboard's own exit handlers."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


def _bind(port: int) -> socket.socket | None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform != "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", port))
    except OSError:
        sock.close()
        return None
    sock.set_inheritable(False)
    return sock


def _start_fake_robots(config: Config) -> tuple[Config, dict[str, SimProcess]]:
    """One fake-robot process per configured robot (``core.md`` 3.5)."""
    processes: dict[str, SimProcess] = {}
    addresses: dict[str, AddressConfig] = {}
    try:
        for robot in config.robots:
            process = SimProcess(
                robot.id, config.simulator, robot_type=ROBOT_MODELS[robot.model].robot_type
            )
            addresses[robot.id] = process.start()
            processes[robot.id] = process
        return with_addresses(config, addresses), processes
    except BaseException:
        for process in processes.values():
            process.stop()
        raise


def _serve(runtime: ServerRuntime, server: uvicorn.Server, sock: socket.socket) -> int:
    """Install the exit handlers, serve, and end through the shutdown sequence (``session.md`` 10).

    The web server ending by itself, and an unexpected error in the main thread, request the
    shutdown too. The process waits for the sequence no longer than 4.5 s after the first
    request, however long the web server took to stop.
    """
    reason = "server_exit"
    try:
        install_exit_handlers(runtime.request_shutdown, runtime.wait_shutdown)
        try:
            server.run(sockets=[sock])
        except SystemExit as exc:
            _log.error("the web server could not start (exit %s)", exc.code)
    except KeyboardInterrupt:  # Ctrl+C before the handlers were in place
        reason = "ctrl_c"
    except Exception:  # noqa: BLE001 - whatever failed, the robots must still be shut down
        _log.exception("the server's main thread failed")
        reason = "error"
    runtime.request_shutdown(reason)  # ignored when a signal or console event came first
    if not runtime.wait_shutdown(runtime.exit_wait_s()):
        _log.error("the shutdown sequence did not finish in time")
    if runtime.exit_reason in _CRASH_REASONS:
        return EXIT_INTERNAL
    return runtime.exit_code


def main(argv: Sequence[str] | None = None) -> int:
    """Run the server and return its exit code."""
    wrong = check_python()
    if wrong is not None:
        return wrong
    options = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))

    # 1. Configuration.
    config_path: Path = (
        options.config if options.config is not None else REPOSITORY_ROOT / "config.yaml"
    )
    if options.config is None and options.sim and not config_path.exists():
        config_path = REPOSITORY_ROOT / "config.example.yaml"
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        for problem in exc.problems:
            say(problem)
        return EXIT_CONFIG
    data_dir: Path = (
        options.data_dir
        if options.data_dir is not None
        else resolve_data_dir(config, REPOSITORY_ROOT)
    )
    port: int = options.port if options.port is not None else config.server.port

    # 2. Locks: one server per data directory, and one per PC that talks to a real robot.
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        say(f"The data folder {data_dir} cannot be created: {exc.strerror or exc}.")
        return EXIT_FAILED
    locks = InstanceLocks(data_dir, need_robot_lock=not options.sim)
    holder = locks.acquire()
    if holder is not None:
        say(running_message(holder))
        return EXIT_RUNNING
    handed_over = False
    stop_logging: Callable[[], None] | None = None
    processes: dict[str, SimProcess] = {}
    sock: socket.socket | None = None
    try:
        # The port is bound now rather than last, so that a port in use is found before any
        # fake robot is started or any robot is contacted.
        sock = _bind(port)
        if sock is None:
            say(
                f"Port {port} is in use by another program. "
                "Close it, or set server.port in config.yaml."
            )
            return EXIT_PORT_IN_USE
        started = ServerInfo(
            pid=os.getpid(),
            host="127.0.0.1",
            port=port,
            sim=options.sim,
            server_version=__version__,
            instance_id="",
            started_utc="",
        )
        locks.write_info(started)

        # 3. Logging.
        stop_logging = configure_logging(data_dir, console_level=config.server.console_log_level)

        # Priority class and the interpreter's switch interval: before any fake robot or robot
        # link starts (T7.12i).
        set_process_priority(config.server.process_priority)
        configure_interpreter()

        # 4. Fake robots.
        simulated: frozenset[str] = frozenset()
        if options.sim:
            config, processes = _start_fake_robots(config)
            for process in processes.values():
                process.apply_priority(config.server.process_priority)
            simulated = frozenset(robot.id for robot in config.robots)

        # 5 to 7. Phase lock, token, UI build, registry; exit handlers.
        runtime = ServerRuntime(
            RuntimeOptions(
                config=config,
                config_path=config_path,
                data_dir=data_dir,
                port=port,
                simulated=simulated,
                sim_processes=processes,
                ui_dir=options.ui_dir,
            )
        )
        locks.write_info(
            ServerInfo(
                pid=os.getpid(),
                host="127.0.0.1",
                port=port,
                sim=runtime.sim,
                server_version=__version__,
                instance_id=runtime.instance_id,
                started_utc=runtime.started_utc,
            )
        )
        app = create_app(runtime)
        server = _Server(
            uvicorn.Config(
                app,
                log_config=None,
                access_log=False,
                lifespan="on",
                server_header=False,
                ws_per_message_deflate=False,
                ws_max_size=WS_MAX_FRAME_BYTES,  # ruling 191(c); the test rigs import it too
                timeout_graceful_shutdown=2,
            )
        )
        # Step 1 (`session.md` 10.1): every WebSocket gets `bye` and 1001, then the web server is
        # asked to stop (BOARD.md ruling 187(f)); the shutdown thread does not wait for either.
        context: WebContext = app.state.web
        runtime.add_stop_listener(
            lambda: context.close_sockets_then(lambda: setattr(server, "should_exit", True))
        )
        runtime.add_shutdown_hook(locks.release)
        runtime.add_shutdown_hook(stop_logging)
        runtime.start()
        handed_over = True  # the shutdown sequence now stops the fake robots and frees the rest
        return _serve(runtime, server, sock)
    except CoreError as exc:
        say(str(exc))
        return EXIT_FAILED
    finally:
        if sock is not None:
            sock.close()
        if not handed_over:
            for process in processes.values():
                process.stop()
            locks.release()
            if stop_logging is not None:
                stop_logging()


if __name__ == "__main__":
    raise SystemExit(main())
