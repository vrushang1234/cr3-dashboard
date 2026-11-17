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
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path
from typing import Any, Final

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
        kernel32: Any = ctypes.windll.kernel32  # type: ignore[attr-defined]
        applied = False
        with self._cond:
            while True:
                if self._wanted != applied:
                    applied = self._wanted
                    flags = _ES_CONTINUOUS | (_ES_SYSTEM_REQUIRED if applied else 0)
                    kernel32.SetThreadExecutionState(flags)
                if self._closed:
                    break
                self._cond.wait()
        kernel32.SetThreadExecutionState(_ES_CONTINUOUS)


_CONSOLE_EVENTS: Final = {
    0: "ctrl_c",
    1: "ctrl_break",
    2: "console_close",
    5: "logoff",
    6: "shutdown",
}
_HANDLER_WAIT_S: Final = 4.5
_handler_refs: list[Any] = []  # keeps the ctypes callback alive


def install_exit_handlers(
    request_shutdown: Callable[[str], None],
    wait_done: Callable[[float], bool],
) -> None:
    """Route the system's exit requests to ``request_shutdown(reason)`` (``session.md`` 10.2).

    Windows: the five console events; the handler asks for the shutdown, then blocks until
    ``wait_done(4.5)`` returns, because Windows ends the process when the handler returns.
    Elsewhere: ``SIGINT`` and ``SIGTERM`` (reasons ``ctrl_c`` and ``sigterm``). Call from the
    main thread.
    """
    if _WINDOWS:

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)  # type: ignore[attr-defined]
        def handler(event: int) -> bool:
            reason = _CONSOLE_EVENTS.get(event)
            if reason is None:
                return False
            request_shutdown(reason)
            wait_done(_HANDLER_WAIT_S)
            return True

        _handler_refs.append(handler)
        if not ctypes.windll.kernel32.SetConsoleCtrlHandler(handler, True):  # type: ignore[attr-defined]
            raise OSError("SetConsoleCtrlHandler failed")
        return

    def on_signal(signum: int, _frame: Any) -> None:
        request_shutdown("ctrl_c" if signum == signal.SIGINT else "sigterm")

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
