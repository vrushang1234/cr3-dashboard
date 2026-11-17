"""Small child processes that hold locks, for the tests of the single-instance locks."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

_FILE_LOCK = """
import sys
from pathlib import Path
from backend.core.platform_support import FileLock
lock = FileLock(Path(sys.argv[1]))
print("held" if lock.acquire() else "busy", flush=True)
sys.stdin.read()
"""

_INSTANCE = """
import sys
from pathlib import Path
from backend.session.instance_lock import InstanceLocks, ServerInfo
locks = InstanceLocks(Path(sys.argv[1]), need_robot_lock=sys.argv[2] == "1")
holder = locks.acquire()
if holder is not None:
    print("busy", flush=True)
else:
    locks.write_info(ServerInfo(pid=%(pid)s, host="127.0.0.1", port=%(port)s, sim=%(sim)s,
        server_version="9.9.9", instance_id="child-instance", started_utc="2026-11-17T18:15:00Z"))
    print("held", flush=True)
    sys.stdin.read()
    locks.release()
"""


class Child:
    """A python child that prints one status line and then waits for its standard input to close."""

    def __init__(self, script: str, *args: str, env: dict[str, str] | None = None) -> None:
        merged = {**os.environ, "PYTHONPATH": str(REPO_ROOT), **(env or {})}
        self.proc = subprocess.Popen(
            [sys.executable, "-c", script, *args],
            cwd=REPO_ROOT,
            env=merged,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        assert self.proc.stdout is not None
        self.status = self.proc.stdout.readline().strip()

    def kill(self) -> None:
        """End the child abruptly, as a crash would (no release code runs)."""
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=10)
        self._close()

    def finish(self) -> int:
        """Close its input so it ends in an orderly way."""
        assert self.proc.stdin is not None
        if not self.proc.stdin.closed:
            self.proc.stdin.close()
        code = self.proc.wait(timeout=10)
        self._close()
        return code

    def _close(self) -> None:
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            if stream is not None and not stream.closed:
                stream.close()


def hold_file_lock(path: Path) -> Child:
    return Child(_FILE_LOCK, str(path))


def hold_instance(
    data_dir: Path,
    *,
    need_robot_lock: bool,
    pid: int = 4242,
    port: int = 8123,
    sim: bool = False,
    robot_lock_path: Path | None = None,
) -> Child:
    script = _INSTANCE % {"pid": pid, "port": port, "sim": sim}
    env = {"CR3_ROBOT_LOCK_PATH": str(robot_lock_path)} if robot_lock_path else None
    return Child(script, str(data_dir), "1" if need_robot_lock else "0", env=env)
