"""A fake robot in a child process, for ``--sim`` (core.md 3.5).

The child is ``python -m backend.sim`` with ``--control-stdin``: it prints one JSON line with the
ports it bound, then answers one JSON request per line on its standard input (the line protocol of
``docs/tasks/M2-phase1-server.md`` section 9). It exits when that pipe closes, so it never
outlives the server. ``backend.core`` never imports ``backend.sim``; the two share a pipe and
three sockets.
"""

import contextlib
import json
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Mapping
from pathlib import Path
from queue import Empty, Queue
from typing import IO, Any, Final

from backend.core.config import AddressConfig, SimulatorConfig
from backend.core.errors import CoreError
from backend.core.platform_support import NOT_APPLICABLE, set_process_priority

__all__ = ["SimProcess", "SimProcessError"]

_REPOSITORY_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_STOP_WAIT_S: Final[float] = 2.0
_KILL_WAIT_S: Final[float] = 1.0
_STDERR_LINES: Final[int] = 20
_EOF: Final[object] = object()


class SimProcessError(CoreError):
    """The fake-robot child could not be started or did not behave."""


def _number(value: float) -> str:
    """A command-line number in fixed notation."""
    text = format(float(value), ".6f").rstrip("0")
    return text + "0" if text.endswith(".") else text


class SimProcess:
    """One fake robot in its own process, controlled through its standard input."""

    def __init__(self, robot_id: str, simulator: SimulatorConfig, *, robot_type: int) -> None:
        """Remember the settings; nothing is started until ``start``."""
        self._robot_id = robot_id
        self._simulator = simulator
        self._robot_type = robot_type
        self._process: subprocess.Popen[bytes] | None = None
        self._lines: Queue[object] = Queue()
        self._stderr: deque[str] = deque(maxlen=_STDERR_LINES)
        self._threads: list[threading.Thread] = []
        self._lock = threading.Lock()
        self._next_id = 0
        self._reported_pid: int | None = None

    def _command(self) -> list[str]:
        simulator = self._simulator
        command = [
            sys.executable,
            "-m",
            "backend.sim",
            "--host",
            "127.0.0.1",
            "--dashboard-port",
            "0",
            "--motion-port",
            "0",
            "--feedback-port",
            "0",
            "--control-stdin",
            "--robot-type",
            str(self._robot_type),
            "--time-scale",
            _number(simulator.time_scale),
            "--feedback-period-s",
            _number(simulator.feedback_period_s),
            "--studio-speed-ratio",
            _number(simulator.studio_speed_ratio),
        ]
        if simulator.initial_enabled:
            command.append("--initial-enabled")
        if not simulator.initial_powered:
            command.append("--initial-powered-off")
        if simulator.demo_motion:
            command.append("--demo-motion")
        return command

    def start(self, *, timeout_s: float = 10.0) -> AddressConfig:
        """Start the child and return the addresses it bound; raises ``SimProcessError``."""
        if self._process is not None:
            raise SimProcessError(f"The fake robot of {self._robot_id} is already running.")
        deadline = time.perf_counter() + timeout_s
        options: dict[str, Any] = {}
        if sys.platform == "win32":
            # Its own process group: a Ctrl+C in the console reaches only the server, which
            # then stops the child by closing its input.
            options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            options["start_new_session"] = True
        try:
            process = subprocess.Popen(
                self._command(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=_REPOSITORY_ROOT,
                **options,
            )
        except OSError as exc:
            raise SimProcessError(
                f"The fake robot of {self._robot_id} could not be started: {exc.strerror or exc}."
            ) from exc
        self._process = process
        assert process.stdout is not None
        assert process.stderr is not None
        self._threads = [
            threading.Thread(
                target=self._read_stdout,
                args=(process.stdout,),
                name=f"cr3-simout-{self._robot_id}",
                daemon=True,
            ),
            threading.Thread(
                target=self._read_stderr,
                args=(process.stderr,),
                name=f"cr3-simerr-{self._robot_id}",
                daemon=True,
            ),
        ]
        for thread in self._threads:
            thread.start()
        line = self._next_line(deadline)
        try:
            if line is None:
                raise SimProcessError(
                    f"The fake robot of {self._robot_id} did not report its ports"
                    f"{self._stderr_hint()}."
                )
            try:
                document = json.loads(line)
                reported = document.get("pid")
                self._reported_pid = reported if isinstance(reported, int) else None
                address = AddressConfig(
                    host=str(document["host"]),
                    dashboard_port=int(document["dashboard_port"]),
                    motion_port=int(document["motion_port"]),
                    feedback_port=int(document["feedback_port"]),
                )
            except (ValueError, KeyError, TypeError) as exc:
                raise SimProcessError(
                    f"The fake robot of {self._robot_id} reported its ports in a form this "
                    "server does not understand."
                ) from exc
        except SimProcessError:
            self.stop()
            raise
        return address

    def process_ids(self) -> tuple[int, ...]:
        """The operating-system ids of this fake robot's processes that are ours.

        The process the server started, and the process id the fake robot reported on its first
        line (``os.getpid()`` of the real interpreter). On Windows a virtual environment's
        ``python.exe`` is a launcher whose child is the real interpreter, so the two differ there.
        """
        process = self._process
        if process is None:
            return ()
        ids = [process.pid]
        if self._reported_pid is not None and self._reported_pid not in ids:
            ids.append(self._reported_pid)
        return tuple(ids)

    def apply_priority(self, setting: str, *, library: Any = None) -> str:
        """Give every process of the fake robot the priority class ``setting``.

        Returns the class in force for the real interpreter (the last of ``process_ids``), or
        ``not_applicable`` off Windows. Failures are logged by ``set_process_priority``.
        """
        in_force = NOT_APPLICABLE
        for pid in self.process_ids():
            in_force = set_process_priority(setting, pid=pid, library=library)
        return in_force

    def _read_stdout(self, stream: IO[bytes]) -> None:
        try:
            for raw in stream:
                self._lines.put(raw.decode("utf-8", "replace").strip())
        except OSError, ValueError:
            pass  # the pipe was closed by stop()
        finally:
            self._lines.put(_EOF)

    def _read_stderr(self, stream: IO[bytes]) -> None:
        try:
            for raw in stream:
                self._stderr.append(raw.decode("utf-8", "replace").rstrip())
        except OSError, ValueError:
            pass  # the pipe was closed by stop()

    def _stderr_hint(self) -> str:
        last = next((line for line in reversed(self._stderr) if line), "")
        if not last:
            return ""
        return ": " + last.encode("ascii", "replace").decode("ascii")

    def _next_line(self, deadline: float) -> str | None:
        """The next non-empty output line before ``deadline``; ``None`` at end or timeout."""
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return None
            try:
                item = self._lines.get(timeout=remaining)
            except Empty:
                return None
            if item is _EOF:
                self._lines.put(_EOF)  # keep end-of-output visible to later callers
                return None
            if isinstance(item, str) and item:
                return item

    def control(
        self, op: str, args: Mapping[str, Any], *, timeout_s: float = 2.0
    ) -> dict[str, Any]:
        """Relay one control operation; returns ``{"ok", "result", "error"}``.

        A child that is not running or does not answer in time gives ``ok`` false.
        """
        with self._lock:
            process = self._process
            if process is None or process.stdin is None or process.poll() is not None:
                return {"ok": False, "result": None, "error": "The fake robot is not running."}
            self._next_id += 1
            request_id = self._next_id
            line = json.dumps({"id": request_id, "op": op, "args": dict(args)}, ensure_ascii=True)
            try:
                process.stdin.write(line.encode("ascii") + b"\n")
                process.stdin.flush()
            except OSError:
                return {"ok": False, "result": None, "error": "The fake robot is not running."}
            deadline = time.perf_counter() + timeout_s
            while True:
                text = self._next_line(deadline)
                if text is None:
                    return {
                        "ok": False,
                        "result": None,
                        "error": f"The fake robot did not answer {op} within {timeout_s:g} s.",
                    }
                try:
                    reply = json.loads(text)
                except ValueError:
                    continue
                if not isinstance(reply, dict) or reply.get("id") != request_id:
                    continue  # a late answer to an earlier request that timed out
                ok = reply.get("ok") is True
                return {
                    "ok": ok,
                    "result": reply.get("result") if ok else None,
                    "error": None if ok else str(reply.get("error", "unknown error")),
                }

    def stop(self) -> None:
        """Close the child's input and wait up to 2 s for it to exit; kill it otherwise."""
        process = self._process
        if process is None:
            return
        if process.stdin is not None:
            with contextlib.suppress(OSError):  # already gone
                process.stdin.close()
        try:
            process.wait(timeout=_STOP_WAIT_S)
        except subprocess.TimeoutExpired:
            process.kill()
            # If even that does not end it in time, nothing more can be done here.
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=_KILL_WAIT_S)
        # The child has gone, so both pipes reach their end and the reader threads finish.
        for thread in self._threads:
            thread.join(_KILL_WAIT_S)
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
        self._threads = []
        self._process = None
        self._lines = Queue()
