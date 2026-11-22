"""WP9 (`M7-hardening.md` 11.3): the single-instance locks (`session.md` 3).

Records and checks, on Windows and on Linux (the lock calls differ: `msvcrt.locking` against
`fcntl.flock`):

1. a second server on a data directory that a real server holds: exit 5 and the words;
2. `setup`, `update` and `test.bat` (`scripts/pc_tests.py`) while the checkout's data directory
   is held: exit 5 and the words. The tools are started in a SCRATCH COPY of the checkout (the
   copy the break catalogue makes, `tests.gate.breaks.copy_checkout`), held there: a product that
   stopped refusing would then install, update or run the suite in the copy, never in the
   developer's own checkout (ruling 161(e)). The holder is a child that takes the real lock and
   writes `server.json` (`tests/childproc.py`), as `test_preflight_lock.py` does;
3. `preflight` while the robot lock is held (a temporary lock file) and `reset_check` while the
   data directory is held: exit 5 and the words;
4. `suspend_server` against a lock that is held by something that does not answer as the server:
   exit 1 and "Nothing was changed" (the freezing itself is WP10);
5. the server ended with `Popen.kill()` (`TerminateProcess` on Windows, as `taskkill /F`): a new
   server starts on the same data directory without a manual step.

No Windows-only line. The probe never contacts a robot: `preflight` is refused before it opens a
connection (its host is 0.0.0.0).
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from backend.session.phase_lock import PhaseRecord, write_phase_lock
from tests.childproc import Child, hold_instance
from tests.coreutil import config_document, robot_entry, write_config
from tests.gate.breaks import copy_checkout
from tests.integration.test_server_process import ServerProcess
from tests.serverutil import free_port
from tests.windows.benchutil import REPO_ROOT
from tests.windows.probeutil import Probe

pytestmark = pytest.mark.serial  # d: starts, holds and kills real processes

RUNNING = "Another dashboard server is already running (process {pid}, port {port})."
TOOL_TIMEOUT_S = 45.0


@pytest.fixture
def holders() -> Iterator[list[Child]]:
    made: list[Child] = []
    yield made
    for holder in made:
        holder.finish()


@pytest.fixture
def servers() -> Iterator[list[ServerProcess]]:
    made: list[ServerProcess] = []
    yield made
    for server in made:
        server.kill()


def _run(
    command: list[str], lock: Path, timeout_s: float = TOOL_TIMEOUT_S, *, root: Path = REPO_ROOT
) -> tuple[int, str]:
    """Run `command` in `root` (the checkout, or a scratch copy of it) with `root` first on the
    import path, so that `backend` is the copy's own."""
    env = {**os.environ, "CR3_ROBOT_LOCK_PATH": str(lock), "PYTHONDONTWRITEBYTECODE": "1"}
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(root), env.get("PYTHONPATH", "")) if p)
    done = subprocess.run(
        command,
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
        check=False,
    )
    return done.returncode, done.stdout + done.stderr


def _config(tmp_path: Path) -> Path:
    return write_config(
        tmp_path / "cfg" / "config.yaml",
        config_document(
            robots=[robot_entry("r0", "127.0.0.1")], server={"data_dir": str(tmp_path / "data")}
        ),
    )


def _say(text: str) -> str:
    return " ".join(text.split())[:120]


def test_a_second_server_on_the_same_data_directory_is_refused(
    tmp_path: Path, servers: list[ServerProcess], probe: Probe
) -> None:
    config = _config(tmp_path)
    first = ServerProcess(tmp_path, "--sim", config=config)
    servers.append(first)
    first.wait_healthy()
    code, text = _run(
        [
            sys.executable, "-m", "backend.api", "--sim", "--config", str(config),
            "--port", str(free_port()), "--data-dir", str(first.data_dir),
        ],
        tmp_path / "robot.lock",
    )  # fmt: skip
    probe.record("second_server_exit_code", code)
    probe.record("second_server_words", _say(text))
    assert code == 5, text
    assert "Another dashboard server is already running" in text
    assert first.proc.poll() is None


# `setup` is started by `scripts/setup.bat` with the system's Python, never with the checkout's own
# environment (its step S1 refuses that before it looks at any lock), so the probe starts it the
# same way: with the interpreter this environment was made from.
_SYSTEM_PYTHON = getattr(sys, "_base_executable", None) or sys.executable


def test_the_tools_refuse_while_the_checkout_is_held(
    tmp_path: Path, holders: list[Child], probe: Probe
) -> None:
    checkout = tmp_path / "checkout"
    copy_checkout(REPO_ROOT, checkout)
    holder = hold_instance(checkout / "data", need_robot_lock=False, pid=4242, port=8123)
    holders.append(holder)
    assert holder.status == "held"
    lock = tmp_path / "robot.lock"
    tools = {
        "setup": [_SYSTEM_PYTHON, "-m", "backend.tools.setup", "--skip-ui"],
        "update": [sys.executable, "-m", "backend.tools.update", "--no-fetch"],
        "test_bat": [sys.executable, str(checkout / "scripts" / "pc_tests.py"), "--quick"],
    }
    failures = []
    for name, command in tools.items():
        code, text = _run(command, lock, root=checkout)
        probe.record(f"{name}_exit_code", code)
        probe.record(f"{name}_words", _say(text))
        if code != 5 or RUNNING.format(pid=4242, port=8123) not in text:
            failures.append(f"{name}: exit {code}: {_say(text)}")
    assert not failures, failures


def test_preflight_and_reset_check_refuse_while_their_locks_are_held(
    tmp_path: Path, holders: list[Child], probe: Probe
) -> None:
    lock = tmp_path / "robot.lock"
    config = _config(tmp_path)
    write_phase_lock(tmp_path / "data", [PhaseRecord("r0", "127.0.0.1", 2, ())])
    holders.append(
        hold_instance(
            tmp_path / "data", need_robot_lock=True, pid=4242, port=8123, robot_lock_path=lock
        )
    )
    assert holders[-1].status == "held"
    cases = {
        "preflight": [
            sys.executable, "-m", "backend.tools.preflight", "--host", "0.0.0.0",
            "--out", str(tmp_path / "out"), "--no-notes",
        ],
        "reset_check": [
            sys.executable, "-m", "backend.tools.reset_check", "--robot", "r0",
            "--config", str(config),
        ],
    }  # fmt: skip
    failures = []
    for name, command in cases.items():
        code, text = _run(command, lock)
        probe.record(f"{name}_exit_code", code)
        probe.record(f"{name}_words", _say(text))
        # the robot lock names no process (the holder's record is per data directory)
        words = RUNNING.format(pid=4242, port=8123) if name == "reset_check" else RUNNING[:44]
        if code != 5 or words not in text:
            failures.append(f"{name}: exit {code}: {_say(text)}")
    assert not failures, failures
    assert not (tmp_path / "out").exists() or not any((tmp_path / "out").iterdir())


def test_suspend_server_does_not_freeze_what_does_not_answer_as_the_server(
    tmp_path: Path, holders: list[Child], probe: Probe
) -> None:
    config = _config(tmp_path)
    holders.append(
        hold_instance(tmp_path / "data", need_robot_lock=False, pid=4242, port=free_port())
    )
    assert holders[-1].status == "held"
    code, text = _run(
        [
            sys.executable, "-m", "backend.tools.suspend_server", "--after", "0", "--for", "1",
            "--config", str(config),
        ],
        tmp_path / "robot.lock",
    )  # fmt: skip
    probe.record("suspend_server_exit_code", code)
    probe.record("suspend_server_words", _say(text))
    assert code == 1, text
    assert "Nothing was changed" in text


def test_a_killed_server_leaves_nothing_to_clear_by_hand(
    tmp_path: Path, servers: list[ServerProcess], probe: Probe
) -> None:
    config = _config(tmp_path)
    first = ServerProcess(tmp_path, "--sim", config=config)
    servers.append(first)
    first.wait_healthy()
    first.kill()  # TerminateProcess on Windows: no shutdown code runs
    second = ServerProcess(tmp_path, "--sim", config=config)
    servers.append(second)
    second.wait_healthy()
    probe.record("start_after_kill_succeeded", second.proc.poll() is None)
    assert second.proc.poll() is None
