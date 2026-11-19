"""`reset_check` (tools.md 9, BOARD.md ruling 115(d)): the result file is written BEFORE the checks
are printed, and a write of the command that had not returned is "possibly sent", never "nothing
was sent".

- The tool runs as a real subprocess on a fake robot, its standard output a pipe read line by
  line and its standard input a pseudo-terminal (the tool wants a terminal). When the first line
  about the command arrives, and when the first `R01` line arrives, the result file is already
  there and complete. With the console blocked (a pipe nobody reads, filled so that the first
  write after the command blocks) the file still appears, with the tool stuck in that write.
- "May have been sent": the thread that writes the command does not return within the tool's
  waits. The network cannot do that to a 13-byte write (the send timeout is 2 s and a socket's
  send buffer takes 13 bytes however full the peer's is), so this test puts a stand-in
  `ControlDashboard` whose `send` does not return into the tool's module (in-process, the
  tool's `main` called directly) and says so here; nothing is added to `backend/sim/`.
- A normal run says `sent` `"yes"` (`test_reset_check.py` checks the whole document).

The POSIX-only tests need a pseudo-terminal and `F_SETPIPE_SZ`.
"""

# ruff: noqa: F811  (the fixtures of test_reset_check are imported and used by name)
from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from backend.tools import reset_check
from tests.childproc import REPO_ROOT
from tests.integration.test_reset_check import (  # noqa: F401  (fixtures are used by name)
    CONFIRM,
    SENT_NOTHING,
    Rig,
    _robot_lock,
    line,
    make_rig,
    rig,
    statuses,
)
from tests.support import wait_until

POSIX = os.name == "posix"
MAY_HAVE_BEEN_SENT = "The command may have been sent; no reply."
PIPE_BYTES = 4096


def result_files(rig: Rig) -> list[Path]:
    return [p for p in rig.results() if p.suffix == ".json"]


def readable_result(rig: Rig) -> dict[str, Any] | None:
    """The result file as a whole document, or None if there is no (complete) file yet."""
    files = result_files(rig)
    if not files:
        return None
    try:
        document = json.loads(files[-1].read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    return document if isinstance(document, dict) else None


class Tool:
    """The tool as a subprocess with a terminal for input and a pipe for output."""

    def __init__(self, rig: Rig, stdout: int | None = None) -> None:
        import pty  # noqa: PLC0415 - POSIX only

        master, slave = pty.openpty()
        self.master = master
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "backend.tools.reset_check",
                "--robot",
                "cr3",
                "--config",
                str(rig.config),
            ],
            cwd=REPO_ROOT,
            stdin=slave,
            stdout=subprocess.PIPE if stdout is None else stdout,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
            start_new_session=True,
        )
        os.close(slave)
        os.write(master, (CONFIRM + "\n").encode())
        self.watchdog = threading.Timer(90.0, self.proc.kill)
        self.watchdog.daemon = True
        self.watchdog.start()

    def close(self) -> None:
        self.watchdog.cancel()
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=10)
        if self.proc.stdout is not None:
            self.proc.stdout.close()
        with contextlib.suppress(OSError):
            os.close(self.master)


@pytest.mark.skipif(not POSIX, reason="needs a pseudo-terminal")
def test_the_result_file_is_there_before_the_first_check_line_arrives(rig: Rig) -> None:
    tool = Tool(rig)
    try:
        assert tool.proc.stdout is not None
        seen: list[tuple[str, dict[str, Any] | None, int]] = []
        for raw in tool.proc.stdout:
            text = raw.rstrip("\n")
            seen.append((text, readable_result(rig), len(result_files(rig))))
        assert tool.proc.wait(timeout=10) == 0, [t for t, _, _ in seen]
    finally:
        tool.close()
    texts = [t for t, _, _ in seen]
    about = next(
        i for i, t in enumerate(texts) if t.startswith("The command ResetRobot() was sent")
    )
    r01 = next(i for i, t in enumerate(texts) if t.startswith("[PASS] R01 "))
    assert about < r01
    for i in range(about):
        assert seen[i][2] == 0, f"a result file before the command was written: {texts[i]!r}"
    for i in range(about, len(texts)):
        document = seen[i][1]
        assert document is not None, f"no complete result file when {texts[i]!r} arrived"
        assert document["sent"] == "yes"
        assert [c["id"] for c in document["checks"]] == ["R01", "R02", "R03", "R04", "R05"]
        assert seen[i][2] == 1


@pytest.mark.skipif(
    not POSIX or not hasattr(__import__("fcntl"), "F_SETPIPE_SZ"),
    reason="needs a pseudo-terminal and a pipe of a chosen size (Linux)",
)
def test_a_console_that_blocks_after_the_command_does_not_lose_the_result_file(rig: Rig) -> None:
    import fcntl  # noqa: PLC0415 - POSIX only

    # Run 1 measures how many bytes the tool prints before the command is written.
    first = Tool(rig)
    try:
        assert first.proc.stdout is not None
        output = first.proc.stdout.read()
        assert first.proc.wait(timeout=10) == 0, output
    finally:
        first.close()
    before_command = output[: output.index("The command ResetRobot()")]
    assert before_command.isascii()
    room = PIPE_BYTES - len(before_command.encode("ascii")) - 10  # then 10 bytes are left
    assert room > 0
    files_before = len(result_files(rig))
    sent_before = rig.resets()

    # Run 2: a pipe of one page that nobody reads, filled so that everything the tool prints before
    # the command fits and the first line after it (47 bytes or more) blocks.
    read_fd, write_fd = os.pipe()
    fcntl.fcntl(write_fd, fcntl.F_SETPIPE_SZ, PIPE_BYTES)
    os.write(write_fd, b"." * room)
    tool = Tool(rig, stdout=write_fd)
    os.close(write_fd)
    try:
        wait_until(lambda: len(result_files(rig)) == files_before + 1, 30.0, "the result file")
        document = readable_result(rig)
        assert document is not None
        assert document["sent"] == "yes"
        wait_until(lambda: rig.resets() == sent_before + 1, 5.0, "ResetRobot received")
        # the console is really blocked: the tool is stuck in its first write after the command
        time.sleep(0.5)
        assert tool.proc.poll() is None, "the tool was not blocked on its console"
        # now read: the tool ends and says everything
        os.set_blocking(read_fd, True)
        chunks: list[bytes] = []
        while True:
            data = os.read(read_fd, 65536)
            if not data:
                break
            chunks.append(data)
        assert tool.proc.wait(timeout=10) == 0
    finally:
        tool.close()
        os.close(read_fd)
    text = b"".join(chunks).decode("ascii")
    assert "[PASS] R01 " in text, text
    assert len(result_files(rig)) == files_before + 1, "one file per run"


def test_a_write_of_the_command_that_does_not_return_is_possibly_sent_never_nothing_sent(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tool's thread is stuck in `send` past the 3 s of observation and the 3 s of joining."""
    release = threading.Event()
    calls: list[str] = []

    class StuckDashboard(reset_check.ControlDashboard):
        def send(self, command: str) -> Any:
            calls.append(command)
            release.wait(30.0)  # the write has not returned when the tool stops waiting
            raise OSError("the stand-in was released")

    monkeypatch.setattr(reset_check, "ControlDashboard", StuckDashboard)
    try:
        code, text = rig.run()
    finally:
        release.set()
    assert code == 1, text
    assert calls == ["ResetRobot()"]
    assert SENT_NOTHING not in text, text
    assert "Nothing was sent" not in text
    assert f"[FAIL] R01 {MAY_HAVE_BEEN_SENT}" in text, text
    assert "may have been sent" in text.lower()
    assert "Result: FAIL" in text, text
    document = rig.result()
    assert document["sent"] == "unknown"
    assert document["command"] == "ResetRobot()"
    checks = {c["id"]: c for c in document["checks"]}
    assert checks["R01"]["status"] == "FAIL"
    assert checks["R01"]["text"] == MAY_HAVE_BEEN_SENT
    assert statuses(document)["R01"] == "FAIL"
    assert document["reply_time_ms"] is None


def test_a_normal_run_says_it_was_sent(rig: Rig) -> None:
    code, text = rig.run()
    assert code == 0, text
    assert rig.result()["sent"] == "yes"
    assert "may have been sent" not in text
    assert line(text, "R01").startswith("[PASS] R01 ")
