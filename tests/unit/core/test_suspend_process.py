"""`suspend_process` and `resume_process` of `backend/core/platform_support.py` (`tools.md` 10,
BOARD.md ruling 106): the freeze and the release of one process.

- On this kind of system (POSIX), against a real child process that stamps the time into a file
  every few milliseconds: frozen, the stamps stop; let run again, they go on; a process that does
  not exist is an `OSError` with a plain reason.
- `install_release_handlers` (ruling 115(a)): on POSIX, SIGINT, SIGTERM and SIGHUP only ask for
  the release, nothing else, and `restore` puts the previous handlers back; its Windows path
  through a stand-in `kernel32` (the console handler is registered for the close, log-off and
  shutdown events, asks for the release, waits up to 3 s, answers true; after `restore` it
  answers false; the callback object stays referenced).
- The Windows path, through the `library=` parameter with a stand-in library (as the priority
  code is tested): `OpenProcess` with `PROCESS_SUSPEND_RESUME` and the pid, `NtSuspendProcess`
  or `NtResumeProcess` on that handle, the handle always closed; a failed `OpenProcess` and a
  non-zero status are `OSError`s with a plain reason.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.core import platform_support
from backend.core.platform_support import (
    install_release_handlers,
    resume_process,
    suspend_process,
)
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


# -- install_release_handlers ----------------------------------------------------------------


class Calls:
    """`request_release` and `wait_done` that only count their calls."""

    def __init__(self, wait_result: bool = True) -> None:
        self.requested = 0
        self.waited: list[float] = []
        self.wait_result = wait_result

    def request(self) -> None:
        self.requested += 1

    def wait(self, timeout_s: float) -> bool:
        self.waited.append(timeout_s)
        return self.wait_result


POSIX_SIGNALS = [signal.SIGINT] + [
    getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name)
]


@pytest.fixture
def known_handlers() -> Iterator[dict[int, Callable[..., Any]]]:
    """Distinct handlers of our own in place of the test runner's, put back afterwards."""
    saved = {sig: signal.getsignal(sig) for sig in POSIX_SIGNALS}
    ours: dict[int, Callable[..., Any]] = {}
    for sig in POSIX_SIGNALS:

        def previous(_signum: int, _frame: Any, sig: int = sig) -> None:
            raise AssertionError(f"the previous handler of {sig} ran")

        ours[sig] = previous
        signal.signal(sig, previous)
    try:
        yield ours
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)


@pytest.mark.skipif(not POSIX, reason="the POSIX path (signals)")
@pytest.mark.parametrize("name", ["SIGINT", "SIGTERM", "SIGHUP"])
@pytest.mark.usefixtures("known_handlers")
def test_posix_each_signal_only_asks_for_the_release_and_the_tool_is_not_interrupted(
    name: str,
) -> None:
    sig = getattr(signal, name)
    calls = Calls()
    restore = install_release_handlers(calls.request, calls.wait)
    try:
        os.kill(os.getpid(), sig)  # a KeyboardInterrupt or a SystemExit here would end the test
        wait_until(lambda: calls.requested >= 1, 2.0, "the release requested")
        os.kill(os.getpid(), sig)  # a second one changes nothing but asks again
        wait_until(lambda: calls.requested >= 2, 2.0, "asked again")
    finally:
        restore()
    assert calls.waited == [], "the signal handlers must not wait: they only request"


@pytest.mark.skipif(not POSIX, reason="the POSIX path (signals)")
def test_posix_the_previous_handlers_are_restored(
    known_handlers: dict[int, Callable[..., Any]],
) -> None:
    calls = Calls()
    restore = install_release_handlers(calls.request, calls.wait)
    for sig in POSIX_SIGNALS:
        assert signal.getsignal(sig) is not known_handlers[sig], sig
        assert callable(signal.getsignal(sig))
    restore()
    for sig in POSIX_SIGNALS:
        assert signal.getsignal(sig) is known_handlers[sig], sig
    # after the restore a request does not reach the tool's release any more

    def ask_to_end() -> None:
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(0.2)

    with pytest.raises(AssertionError, match="previous handler"):
        ask_to_end()
    assert calls.requested == 0


class FakeKernel32:
    """`SetConsoleCtrlHandler` of a stand-in `kernel32`; keeps what was registered."""

    def __init__(self, result: int = 1) -> None:
        self.result = result
        self.registered: list[tuple[Any, bool]] = []

    def SetConsoleCtrlHandler(self, callback: Any, add: bool) -> int:
        self.registered.append((callback, add))
        return self.result


class FakeRoutine:
    """Stands for the ctypes `WINFUNCTYPE` prototype: wraps the python routine, callable."""

    def __init__(self, routine: Callable[[int], int]) -> None:
        self.routine = routine

    def __call__(self, event: int) -> int:
        return self.routine(event)


CTRL_C, CTRL_BREAK, CTRL_CLOSE, CTRL_LOGOFF, CTRL_SHUTDOWN = 0, 1, 2, 5, 6


@pytest.fixture
def windows_path(
    monkeypatch: pytest.MonkeyPatch,
    known_handlers: dict[int, Callable[..., Any]],  # noqa: ARG001 - the signal handlers put back
) -> FakeKernel32:
    """The module on its Windows path with a stand-in `kernel32` (nothing real is registered)."""
    kernel = FakeKernel32()
    monkeypatch.setattr(platform_support, "_WINDOWS", True)
    monkeypatch.setattr(platform_support, "_kernel32", lambda: kernel)
    monkeypatch.setattr(platform_support, "_HANDLER_ROUTINE", FakeRoutine, raising=False)
    return kernel


def _routine(kernel: FakeKernel32) -> FakeRoutine:
    assert len(kernel.registered) == 1, kernel.registered
    callback, add = kernel.registered[0]
    assert add is True
    return callback  # type: ignore[no-any-return]


@pytest.mark.parametrize("event", [CTRL_CLOSE, CTRL_LOGOFF, CTRL_SHUTDOWN])
def test_windows_the_close_logoff_and_shutdown_events_request_wait_up_to_3_s_and_answer_true(
    windows_path: FakeKernel32, event: int
) -> None:
    calls = Calls()
    restore = install_release_handlers(calls.request, calls.wait)
    try:
        routine = _routine(windows_path)
        assert routine(event) == 1  # true: Windows ends the process as soon as it returns
        assert calls.requested == 1
        assert calls.waited == [3.0]
    finally:
        restore()


@pytest.mark.parametrize("event", [CTRL_C, CTRL_BREAK, 3, 4, 7, 99])
def test_windows_any_other_event_is_left_to_the_next_handler(
    windows_path: FakeKernel32, event: int
) -> None:
    calls = Calls()
    restore = install_release_handlers(calls.request, calls.wait)
    try:
        routine = _routine(windows_path)
        assert routine(event) == 0
        assert (calls.requested, calls.waited) == (0, [])
    finally:
        restore()


def test_windows_after_the_restore_the_handler_answers_false_and_asks_for_nothing(
    windows_path: FakeKernel32, known_handlers: dict[int, Callable[..., Any]]
) -> None:
    calls = Calls()
    restore = install_release_handlers(calls.request, calls.wait)
    routine = _routine(windows_path)
    assert routine(CTRL_CLOSE) == 1
    restore()
    for event in (CTRL_CLOSE, CTRL_LOGOFF, CTRL_SHUTDOWN):
        assert routine(event) == 0
    assert calls.requested == 1  # only the one before the restore
    assert calls.waited == [3.0]
    # the signal handlers of the previous owner are back as well
    for sig in POSIX_SIGNALS:
        assert signal.getsignal(sig) is known_handlers[sig]


def test_windows_the_handler_waits_for_the_release_and_does_not_return_before_it(
    windows_path: FakeKernel32,
) -> None:
    """Windows ends the process as soon as the handler returns: it must not return before
    `wait_done` has."""
    order: list[str] = []

    def request() -> None:
        order.append("request")

    def wait(timeout_s: float) -> bool:
        order.append(f"wait {timeout_s:g}")
        time.sleep(0.1)
        order.append("waited")
        return True

    restore = install_release_handlers(request, wait)
    try:
        assert _routine(windows_path)(CTRL_SHUTDOWN) == 1
        order.append("returned")
    finally:
        restore()
    assert order == ["request", "wait 3", "waited", "returned"]


def test_windows_the_registered_callback_stays_referenced(
    windows_path: FakeKernel32,
) -> None:
    """A callback that is collected crashes the handler thread: the module keeps it."""
    before = len(platform_support._handler_refs)
    calls = Calls()
    restore = install_release_handlers(calls.request, calls.wait)
    try:
        routine = _routine(windows_path)
        assert len(platform_support._handler_refs) == before + 1
        assert platform_support._handler_refs[-1] is routine
    finally:
        restore()
    assert platform_support._handler_refs[-1] is routine, "still referenced after the restore"
    platform_support._handler_refs.pop()  # the stand-in was never real: leave the list as found
