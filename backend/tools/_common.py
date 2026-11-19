"""Shared parts of the operator tools (``docs/architecture/tools.md`` section 1).

Standard library only at import time: ``setup`` and ``update`` run before the environment exists.
The one exception is ``server_running``, which imports the instance lock when it is called (that
module needs nothing outside the standard library either).
"""

import http.client
import io
import json
import shutil
import socket
import subprocess
import sys
import traceback
import urllib.request
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, TextIO

import backend

__all__ = [
    "EXIT_BAD_OPTIONS",
    "EXIT_CONFIG",
    "EXIT_FAILED",
    "EXIT_INTERNAL",
    "EXIT_INTERRUPTED",
    "EXIT_OK",
    "EXIT_PORT_IN_USE",
    "EXIT_RUNNING",
    "EXIT_UI",
    "EXIT_WRONG_PYTHON",
    "NEXT_PHASE_UNLOCKS",
    "PHASE_COUNT",
    "REPOSITORY_ROOT",
    "REQUIRED_PYTHON",
    "Runner",
    "check_python",
    "default_data_dir",
    "default_runner",
    "guard",
    "health_instance_id",
    "health_ok",
    "in_repository_venv",
    "level_text",
    "port_free",
    "run_capture",
    "running_message",
    "say",
    "server_running",
    "venv_python",
]

EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_BAD_OPTIONS: Final = 2
EXIT_WRONG_PYTHON: Final = 3
EXIT_CONFIG: Final = 4
EXIT_RUNNING: Final = 5
EXIT_PORT_IN_USE: Final = 6
EXIT_UI: Final = 7
EXIT_INTERNAL: Final = 70
EXIT_INTERRUPTED: Final = 130

REQUIRED_PYTHON: Final = (3, 14)
REPOSITORY_ROOT: Final[Path] = Path(backend.__file__).resolve().parent.parent
PHASE_COUNT: Final = 5

# What marking phase N as passed unlocks (session.md 8.2), in words for the operator.
NEXT_PHASE_UNLOCKS: Final[dict[int, str]] = {
    0: "watch, record, export diagnostics, run the self-test",
    1: "power on, enable, disable, clear errors, speed, Stop, control lock",
    2: "joint jog and Cartesian steps",
    3: "saved points, go-to, drag mode, gripper",
    4: "nothing further (Phase 4 is only recorded as passed)",
}

# (argv, cwd) -> exit code. Output is written to ``sys.stdout`` as it arrives; tests replace this.
Runner = Callable[[Sequence[str], Path | None], int]


def say(text: str = "") -> None:
    """Print one line to the console, replacing every non-ASCII character with ``?``."""
    stream = sys.stdout
    stream.write(text.encode("ascii", "replace").decode("ascii") + "\n")
    stream.flush()


def check_python() -> int | None:
    """None if this is Python 3.14, else print the message and return 3."""
    if tuple(sys.version_info[:2]) == REQUIRED_PYTHON:
        return None
    found = ".".join(str(part) for part in tuple(sys.version_info[:3]))
    say(f"This tool needs Python 3.14. Found {found}.")
    return EXIT_WRONG_PYTHON


def default_data_dir() -> Path:
    """The data directory of a checkout that has not been configured: ``<root>/data``."""
    return REPOSITORY_ROOT / "data"


def venv_python(root: Path) -> Path:
    """The interpreter of the repository's ``.venv``."""
    if sys.platform == "win32":
        return root / ".venv" / "Scripts" / "python.exe"
    return root / ".venv" / "bin" / "python"


def level_text(passed: int | None) -> str:
    """``Phase 1 passed; next to test: Phase 2`` and its variants."""
    if passed is None:
        return "no phase passed; next to test: Phase 0"
    if passed >= PHASE_COUNT - 1:
        return f"Phase {passed} passed; nothing further to test"
    return f"Phase {passed} passed; next to test: Phase {passed + 1}"


def default_runner(argv: Sequence[str], cwd: Path | None) -> int:
    """Run a program, showing its output (both streams) as it arrives. Returns its exit code.

    A program that cannot be started is reported and gives 127.
    """
    program = shutil.which(argv[0]) or argv[0]
    command = [program, *argv[1:]]
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError:
        say(f"{argv[0]} was not found on this PC.")
        return 127
    except OSError as exc:
        say(f"{argv[0]} could not be started: {exc.strerror or exc}.")
        return 127
    try:
        if process.stdout is not None:
            for line in process.stdout:
                say(line.rstrip("\r\n"))
        return process.wait()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        if process.stdout is not None:
            process.stdout.close()


class _Tee(io.TextIOBase):
    """Collects what is written; optionally passes it on."""

    def __init__(self, target: TextIO | None) -> None:
        self._target = target
        self.parts: list[str] = []

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.parts.append(text)
        if self._target is not None:
            self._target.write(text)
        return len(text)

    def flush(self) -> None:
        if self._target is not None:
            self._target.flush()


def run_capture(
    run: Runner, argv: Sequence[str], cwd: Path | None = None, *, show: bool = False
) -> tuple[int, str]:
    """Run through ``run`` and also return what it printed (the default runner merges stderr
    into it). With ``show`` the output is also passed on to the console as it arrives."""
    original = sys.stdout
    tee = _Tee(original if show else None)
    sys.stdout = tee
    try:
        code = run(argv, cwd)
    finally:
        sys.stdout = original
    return code, "".join(tee.parts)


def server_running(data_dir: Path) -> Any:
    """``ServerInfo`` of the server holding the checkout lock of ``data_dir``, or None."""
    # Imported late so that the Python version check can run on an older interpreter first.
    from backend.session.instance_lock import running_server  # noqa: PLC0415

    return running_server(data_dir)


def running_message(info: Any) -> str:
    """The sentence naming the process and port of a running server."""
    return f"Another dashboard server is already running (process {info.pid}, port {info.port})."


def _log_unexpected(tool: str) -> None:
    try:
        log_dir = default_data_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        with (log_dir / "tools.log").open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(f"{stamp} {tool}\n{traceback.format_exc()}\n")
    except OSError:
        return


def guard(tool: str, body: Callable[[], int]) -> int:
    """Run a tool body; turn Ctrl+C into 130 and any unexpected error into one line and 70."""
    try:
        return body()
    except KeyboardInterrupt:
        say("Interrupted.")
        return EXIT_INTERRUPTED
    except Exception:  # noqa: BLE001 - the tool's last line of defence
        _log_unexpected(tool)
        say(f"The {tool} tool stopped because of an unexpected error. See data/logs/tools.log.")
        return EXIT_INTERNAL


def port_free(port: int) -> bool:
    """True if ``127.0.0.1:<port>`` can be bound now."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform != "win32":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", port))
    except OSError:
        return False
    finally:
        probe.close()
    return True


def health_ok(port: int, timeout_s: float) -> bool:
    """True if ``GET /api/v1/health`` on ``127.0.0.1:<port>`` answers 200 within ``timeout_s``."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/v1/health", timeout=timeout_s) as reply:
            return bool(reply.status == 200)
    except OSError:
        return False
    except ValueError:
        return False
    except http.client.HTTPException:
        return False


def health_instance_id(port: int, timeout_s: float) -> str | None:
    """The ``instance_id`` that ``GET /api/v1/health`` on ``127.0.0.1:<port>`` answers within
    ``timeout_s``, or None if it does not answer 200 with one."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/v1/health", timeout=timeout_s) as reply:
            if reply.status != 200:
                return None
            body = json.loads(reply.read(65536).decode("utf-8"))
    except OSError, ValueError, http.client.HTTPException:
        return None
    value = body.get("instance_id") if isinstance(body, dict) else None
    return value if isinstance(value, str) and value else None


def in_repository_venv() -> bool:
    """True if this interpreter belongs to the repository's own ``.venv``."""
    if sys.prefix == sys.base_prefix:
        return False
    try:
        return Path(sys.prefix).resolve() == (REPOSITORY_ROOT / ".venv").resolve()
    except OSError:
        return False
