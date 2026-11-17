"""Operating-system specifics: file locks, state directory, keep-awake, exit handlers.

This is the only module that uses ``msvcrt``, ``fcntl``, ``ctypes.windll`` or signal handlers.
"""

from __future__ import annotations

import ctypes
import logging
import os
import signal
import sys
import threading
from collections.abc import Callable, Mapping
from ctypes import wintypes
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

__all__ = [
    "CONSOLE_EVENTS",
    "CONSOLE_HANDLER_WAIT_S",
    "CTRL_BREAK_EVENT",
    "CTRL_CLOSE_EVENT",
    "CTRL_C_EVENT",
    "CTRL_LOGOFF_EVENT",
    "CTRL_SHUTDOWN_EVENT",
    "FileLock",
    "KeepAwake",
    "console_handler",
    "install_exit_handlers",
    "user_state_dir",
]

_log = logging.getLogger("cr3.platform")

_WINDOWS: Final = sys.platform == "win32"

if _WINDOWS:
    import msvcrt
else:
    import fcntl


class FileLock:
    """An operating-system lock on byte 0 of a file. Never waits; the system frees it on exit."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._fd: int | None = None

    @property
    def path(self) -> Path:
        return self._path

    @property
    def held(self) -> bool:
        return self._fd is not None

    def acquire(self) -> bool:
        """Take the lock. False if another holder has it; True also if already held here."""
        if self._fd is not None:
            return True
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            if _WINDOWS:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def release(self) -> None:
        """Free the lock if held."""
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            if _WINDOWS:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            os.close(fd)


def user_state_dir() -> Path:
    """``%LOCALAPPDATA%`` on Windows, else ``$XDG_STATE_HOME`` or ``~/.local/state``."""
    if _WINDOWS:
        base = os.environ.get("LOCALAPPDATA")
        return Path(base) if base else Path.home() / "AppData" / "Local"
    base = os.environ.get("XDG_STATE_HOME")
    if base and Path(base).is_absolute():
        return Path(base)
    return Path.home() / ".local" / "state"


_ES_CONTINUOUS: Final = 0x80000000
_ES_SYSTEM_REQUIRED: Final = 0x00000001

if _WINDOWS:
    # BOOL WINAPI HandlerRoutine(DWORD dwCtrlType)
    _HANDLER_ROUTINE: Any = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)  # type: ignore[attr-defined]


def _kernel32() -> Any:
    """A private kernel32 handle with exact prototypes (Windows only).

    A private ``WinDLL`` rather than the shared ``ctypes.windll.kernel32``, whose prototypes any
    other package in the process may change. ``use_last_error`` keeps ``GetLastError`` for
    ``ctypes.get_last_error()``.
    """
    kernel32: Any = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    # EXECUTION_STATE WINAPI SetThreadExecutionState(EXECUTION_STATE esFlags); 0 on failure.
    kernel32.SetThreadExecutionState.argtypes = (wintypes.DWORD,)
    kernel32.SetThreadExecutionState.restype = wintypes.DWORD
    # BOOL WINAPI SetConsoleCtrlHandler(PHANDLER_ROUTINE HandlerRoutine, BOOL Add)
    kernel32.SetConsoleCtrlHandler.argtypes = (_HANDLER_ROUTINE, wintypes.BOOL)
    kernel32.SetConsoleCtrlHandler.restype = wintypes.BOOL
    return kernel32


def _set_execution_state(kernel32: Any, flags: int) -> None:
    """``SetThreadExecutionState(flags)`` for the calling thread; logs a failure."""
    if kernel32.SetThreadExecutionState(flags) == 0:
        _log.warning(
            "SetThreadExecutionState(0x%08X) failed (error %d)", flags, ctypes.get_last_error()
        )


class KeepAwake:
    """Keeps Windows from sleeping while wanted; a no-op (one INFO line) elsewhere.

    ``SetThreadExecutionState`` applies to the calling thread, so the calls are made from one
    thread that lives until ``close``.
    """

    def __init__(self) -> None:
        self._wanted = False
        self._closed = False
        self._cond = threading.Condition()
        self._thread: threading.Thread | None = None
        self._logged = False

    def set(self, wanted: bool) -> None:
        """Idempotent. Do nothing off Windows."""
        if not _WINDOWS:
            if not self._logged:
                self._logged = True
                _log.info("Keep-awake is not needed on this system; nothing to do.")
            return
        with self._cond:
            if self._closed or wanted == self._wanted:
                return
            self._wanted = wanted
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="cr3-keepawake", daemon=True)
                self._thread.start()
            self._cond.notify_all()

    def close(self) -> None:
        """Release the hold and stop the thread."""
        with self._cond:
            self._closed = True
            self._wanted = False
            self._cond.notify_all()
            thread = self._thread
        if thread is not None:
            thread.join(timeout=1.0)

    def _run(self) -> None:
        # ES_CONTINUOUS state belongs to the thread that set it, so every call is made here.
        kernel32 = _kernel32()
        applied = False
        with self._cond:
            while True:
                if self._wanted != applied:
                    applied = self._wanted
                    flags = _ES_CONTINUOUS | (_ES_SYSTEM_REQUIRED if applied else 0)
                    _set_execution_state(kernel32, flags)
                    _log.info("Keeping the PC awake." if applied else "The PC may sleep again.")
                if self._closed:
                    break
                self._cond.wait()  # woken by set() and close(); no timeout, nothing is paced
        _set_execution_state(kernel32, _ES_CONTINUOUS)


# The console control events of SetConsoleCtrlHandler (wincon.h) and the exit reason of each.
CTRL_C_EVENT: Final = 0
CTRL_BREAK_EVENT: Final = 1
CTRL_CLOSE_EVENT: Final = 2
CTRL_LOGOFF_EVENT: Final = 5
CTRL_SHUTDOWN_EVENT: Final = 6
CONSOLE_EVENTS: Final[Mapping[int, str]] = MappingProxyType(
    {
        CTRL_C_EVENT: "ctrl_c",
        CTRL_BREAK_EVENT: "ctrl_break",
        CTRL_CLOSE_EVENT: "console_close",
        CTRL_LOGOFF_EVENT: "logoff",
        CTRL_SHUTDOWN_EVENT: "shutdown",
    }
)
CONSOLE_HANDLER_WAIT_S: Final = 4.5
_handler_refs: list[Any] = []  # keeps the registered ctypes callbacks alive for the process


def console_handler(
    request_shutdown: Callable[[str], None],
    wait_done: Callable[[float], bool],
) -> Callable[[int], bool]:
    """The console control handler of ``session.md`` 10.2, as a plain function of the event code.

    For each of the five events it asks for the shutdown, then blocks until ``wait_done(4.5)``
    returns (the sequence has finished or 4.5 s have passed) and answers True: Windows ends the
    process as soon as the handler returns from a close, log-off or shutdown event. Any other
    code answers False at once so that the next handler runs. It has no Windows dependency, so
    it can be called directly on every platform; ``install_exit_handlers`` registers it.
    """

    def handle(event: int) -> bool:
        reason = CONSOLE_EVENTS.get(event)
        if reason is None:
            return False
        try:
            request_shutdown(reason)
        except Exception:  # noqa: BLE001 - let the default handling end the process instead
            _log.exception("the shutdown could not be requested for console event %d", event)
            return False
        try:
            wait_done(CONSOLE_HANDLER_WAIT_S)
        except Exception:  # noqa: BLE001 - the shutdown was requested; that is what matters
            _log.exception("waiting for the shutdown failed")
        return True

    return handle


def _register_console_handler(handle: Callable[[int], bool]) -> None:
    """``SetConsoleCtrlHandler(handle, TRUE)``; raises ``OSError`` if Windows refuses.

    Windows calls the routine on a new thread of its own; ctypes takes the GIL for it. Handlers
    run last registered first, so this one runs before the C runtime's (which would raise
    ``KeyboardInterrupt``) and, by answering TRUE, keeps it from running at all.
    """
    kernel32 = _kernel32()

    def routine(event: int) -> int:
        return 1 if handle(int(event)) else 0

    callback = _HANDLER_ROUTINE(routine)
    _handler_refs.append(callback)  # a collected callback would crash the handler thread
    if not kernel32.SetConsoleCtrlHandler(callback, True):
        error = ctypes.get_last_error()
        raise OSError(error, f"SetConsoleCtrlHandler failed (error {error})")


def install_exit_handlers(
    request_shutdown: Callable[[str], None],
    wait_done: Callable[[float], bool],
) -> Callable[[int], bool]:
    """Route the system's exit requests to ``request_shutdown(reason)`` (``session.md`` 10.2).

    Windows: registers ``console_handler`` for the five console events. Elsewhere: ``SIGINT``
    and ``SIGTERM`` (reasons ``ctrl_c`` and ``sigterm``). Call from the main thread. Returns the
    console handler (registered with Windows only on Windows), so it can be called directly.
    """
    handle = console_handler(request_shutdown, wait_done)
    if _WINDOWS:
        _register_console_handler(handle)
        return handle

    def on_signal(signum: int, _frame: Any) -> None:
        request_shutdown("ctrl_c" if signum == signal.SIGINT else "sigterm")

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    return handle
