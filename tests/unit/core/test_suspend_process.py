"""`suspend_process` and `resume_process` of `backend/core/platform_support.py` (`tools.md` 10,
BOARD.md ruling 106): the freeze and the release of one process.

- On this kind of system (POSIX), against a real child process that stamps the time into a file
  every few milliseconds: frozen, the stamps stop; let run again, they go on; a process that does
  not exist is an `OSError` with a plain reason.
- The Windows path, through the `library=` parameter with a stand-in library (as the priority
  code is tested): `OpenProcess` with `PROCESS_SUSPEND_RESUME` and the pid, `NtSuspendProcess`
  or `NtResumeProcess` on that handle, the handle always closed; a failed `OpenProcess` and a
  non-zero status are `OSError`s with a plain reason.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from backend.core.platform_support import resume_process, suspend_process
from tests.childproc import REPO_ROOT
from tests.support import wait_until

PROCESS_SUSPEND_RESUME = 0x0800
POSIX = os.name == "posix"

STAMPER = """
import sys, time
path = sys.argv[1]
with open(path, "a", encoding="utf-8") as out:
    while True:
        out.write(f"{time.perf_counter_ns()}\\n")
        out.flush()
        time.sleep(0.005)
"""


def stamps(path: Path) -> list[int]:
    if not path.exists():
        return []
    return [int(x) for x in path.read_text(encoding="utf-8").split() if x.isdigit()]


@pytest.fixture
def stamper(tmp_path: Path) -> Iterator[tuple[subprocess.Popen[bytes], Path]]:
    path = tmp_path / "stamps.txt"
    proc = subprocess.Popen([sys.executable, "-c", STAMPER, str(path)], cwd=REPO_ROOT)
    try:
        wait_until(lambda: len(stamps(path)) > 3, 10.0, "the child stamping")
        yield proc, path
    finally:
        if POSIX:
            import signal  # noqa: PLC0415

            if proc.poll() is None:
                os.kill(proc.pid, signal.SIGCONT)
        proc.kill()
        proc.wait(timeout=10)


@pytest.mark.skipif(not POSIX, reason="the POSIX path (SIGSTOP and SIGCONT)")
def test_a_frozen_process_stands_still_and_runs_again_when_resumed(
    stamper: tuple[subprocess.Popen[bytes], Path],
) -> None:
    proc, path = stamper
    suspend_process(proc.pid)
    frozen_at = time.perf_counter_ns()
    time.sleep(0.05)  # a stamp already being written may still land
    count = len(stamps(path))
    time.sleep(0.4)
    assert len(stamps(path)) == count, "the frozen process went on stamping"
    resume_process(proc.pid)
    wait_until(lambda: len(stamps(path)) > count + 3, 5.0, "stamping again")
    gap_ns = max(b - a for a, b in zip(stamps(path), stamps(path)[1:], strict=False))
    assert gap_ns >= 0.4e9, gap_ns
    assert stamps(path)[-1] > frozen_at
    assert proc.poll() is None


@pytest.mark.skipif(not POSIX, reason="the POSIX path")
def test_a_process_that_does_not_exist_is_a_plain_oserror() -> None:
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait(timeout=10)
    for call in (suspend_process, resume_process):
        with pytest.raises(OSError, match="no such process"):
            call(gone.pid)


# -- the Windows path with a stand-in library -------------------------------------------------


class FakeNt:
    """`OpenProcess`, `CloseHandle`, `NtSuspendProcess`, `NtResumeProcess`, `get_last_error`."""

    HANDLE = 0x4242

    def __init__(self, *, open_fails: bool = False, status: int = 0) -> None:
        self.open_fails = open_fails
        self.status = status
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.closed: list[int] = []

    def get_last_error(self) -> int:
        return 5 if self.open_fails else 0

    def OpenProcess(self, access: int, inherit: bool, pid: int) -> int:
        self.calls.append(("OpenProcess", (access, inherit, pid)))
        return 0 if self.open_fails else self.HANDLE

    def CloseHandle(self, handle: int) -> int:
        self.calls.append(("CloseHandle", (handle,)))
        self.closed.append(handle)
        return 1

    def NtSuspendProcess(self, handle: int) -> int:
        self.calls.append(("NtSuspendProcess", (handle,)))
        return self.status

    def NtResumeProcess(self, handle: int) -> int:
        self.calls.append(("NtResumeProcess", (handle,)))
        return self.status


@pytest.mark.parametrize(
    ("call", "function"),
    [(suspend_process, "NtSuspendProcess"), (resume_process, "NtResumeProcess")],
)
def test_the_windows_path_opens_with_suspend_resume_access_calls_and_closes(
    call: object, function: str
) -> None:
    nt = FakeNt()
    call(1234, library=nt)  # type: ignore[operator]
    assert nt.calls == [
        ("OpenProcess", (PROCESS_SUSPEND_RESUME, False, 1234)),
        (function, (FakeNt.HANDLE,)),
        ("CloseHandle", (FakeNt.HANDLE,)),
    ]


@pytest.mark.parametrize("call", [suspend_process, resume_process])
def test_a_failed_open_process_is_a_plain_oserror_and_nothing_else_is_called(call: object) -> None:
    nt = FakeNt(open_fails=True)
    with pytest.raises(OSError, match=r"cannot be opened .*Windows error 5"):
        call(1234, library=nt)  # type: ignore[operator]
    assert [name for name, _ in nt.calls] == ["OpenProcess"]
    assert nt.closed == []


@pytest.mark.parametrize("call", [suspend_process, resume_process])
@pytest.mark.parametrize("status", [-1073741790, 1])  # STATUS_ACCESS_DENIED, any non-zero
def test_a_non_zero_status_is_a_plain_oserror_and_the_handle_is_still_closed(
    call: object, status: int
) -> None:
    nt = FakeNt(status=status)
    with pytest.raises(OSError, match=f"refused .*0x{status & 0xFFFFFFFF:08X}"):
        call(1234, library=nt)  # type: ignore[operator]
    assert nt.closed == [FakeNt.HANDLE]
