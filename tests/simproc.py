"""The standalone fake robot (``python -m backend.sim --control-stdin``) as a child process."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]


class SimProcess:
    """A fake robot in its own process, driven through its standard input and output."""

    def __init__(self, *args: str, control: bool = True) -> None:
        command = [
            sys.executable,
            "-m",
            "backend.sim",
            "--dashboard-port",
            "0",
            "--motion-port",
            "0",
            "--feedback-port",
            "0",
        ]
        if control:
            command.append("--control-stdin")
        self.proc = subprocess.Popen(
            [*command, *args],
            cwd=REPO_ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        assert self.proc.stdout is not None
        line = self.proc.stdout.readline()
        assert line.endswith("\n"), "the fake robot printed no JSON line"
        self.hello: dict[str, Any] = json.loads(line)
        self._next_id = 1

    @property
    def dashboard_port(self) -> int:
        return int(self.hello["dashboard_port"])

    @property
    def feedback_port(self) -> int:
        return int(self.hello["feedback_port"])

    def send_raw(self, line: str) -> dict[str, Any]:
        """Write one line and return the one reply line, parsed."""
        assert self.proc.stdin is not None
        assert self.proc.stdout is not None
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        reply = self.proc.stdout.readline()
        assert reply.endswith("\n"), f"no reply line to {line!r}"
        parsed: dict[str, Any] = json.loads(reply)
        return parsed

    def call(self, op: str, **args: Any) -> dict[str, Any]:
        """Send a request with the next id; the reply must carry the same id."""
        request_id = self._next_id
        self._next_id += 1
        reply = self.send_raw(json.dumps({"id": request_id, "op": op, "args": args}))
        assert reply["id"] == request_id
        return reply

    def ok(self, op: str, **args: Any) -> Any:
        """Send a request that must succeed; returns its result."""
        reply = self.call(op, **args)
        assert reply["ok"] is True, reply
        return reply["result"]

    def close(self) -> int:
        """Close standard input, wait for the process to end and return its exit code."""
        assert self.proc.stdin is not None
        if not self.proc.stdin.closed:
            self.proc.stdin.close()
        try:
            return self.proc.wait(timeout=10)
        finally:
            for stream in (self.proc.stdout, self.proc.stderr):
                if stream is not None:
                    stream.close()

    def kill(self) -> None:
        """Make sure the process is gone (used by fixtures)."""
        if self.proc.poll() is None:
            self.proc.kill()
        self.close()
