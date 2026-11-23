"""Operating-system specifics: file locks, state directory, keep-awake, exit handlers.

This is the only module that uses ``msvcrt``, ``fcntl``, ``ctypes.windll`` or signal handlers.
It also holds every ``ctypes`` and ``/proc`` read of the server's own process figures.
"""

from __future__ import annotations

import ctypes
import gc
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
    "NOT_APPLICABLE",
    "PRIORITY_SETTINGS",
    "SWITCH_INTERVAL_S",
    "UNKNOWN",
    "FileLock",
    "KeepAwake",
    "configure_interpreter",
    "console_handler",
    "install_exit_handlers",
    "install_release_handlers",
    "interpreter_settings",
    "open_fd_count",
    "proc_status_figures",
    "process_priority",
    "resume_process",
    "set_process_priority",
    "suspend_process",
    "user_state_dir",
    "windows_handle_count",
    "windows_memory",
    "windows_thread_count",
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


# ---------------------------------------------------------------------- the interpreter

# T7.12i (BOARD.md rulings 160(c) and 174(b)): every thread of the server shares one interpreter
# with the motion threads, and a thread that keeps it is made to hand it over only after the
# switch interval (CPython's default is 5 ms), each time another thread asks. A motion tick asks
# several times (waking from its sleep, coming back from a socket call), so any stretch of Python
# work anywhere in the server lengthened a tick by up to that much each time. Measured on a full
# day's data, two robots jogging and recording, 30 rounds each: a diagnostics export alone gave
# 143 ServoJ intervals above 35 ms in 6,839 at 5 ms, 5 in 6,914 at 1 ms and none in 6,889 at
# 0.5 ms, at the same cost (the server's CPU 27 to 28 % of one core each time; 1,373 voluntary
# context switches a second at 0.5 ms against 1,309 at 5 ms). 0.2 ms measured the same as 0.5 ms
# with 1,690 switches a second. Not measured on Windows yet: there CPython's wait for the
# interpreter takes whole milliseconds (read from its source), so a value below 1 ms should mean
# "hand over at the next opportunity"; the bench run measures it.
SWITCH_INTERVAL_S: Final = 0.0005


def configure_interpreter(*, switch_interval_s: float = SWITCH_INTERVAL_S) -> dict[str, Any]:
    """Set the interpreter's process-wide timing at start, on every system; return what is in
    force (``interpreter_settings``). Logged once, like the priority class."""
    sys.setswitchinterval(switch_interval_s)
    settings = interpreter_settings()
    _log.info(
        "The interpreter hands over to a waiting thread after %.2f ms (switch interval).",
        settings["switch_interval_s"] * 1000.0,
    )
    return settings


def interpreter_settings() -> dict[str, Any]:
    """The interpreter's settings in force: the switch interval and the collector's thresholds."""
    return {
        "switch_interval_s": sys.getswitchinterval(),
        "gc_thresholds": list(gc.get_threshold()),
    }


# ---------------------------------------------------------------------- process priority

PRIORITY_SETTINGS: Final = ("normal", "above_normal", "high")  # values of server.process_priority
NOT_APPLICABLE: Final = "not_applicable"  # the value in force on systems that ignore the setting
UNKNOWN: Final = "unknown"  # the class could not be read back

_PRIORITY_CLASS: Final[Mapping[str, int]] = MappingProxyType(
    {"normal": 0x20, "above_normal": 0x8000, "high": 0x80}
)  # NORMAL_, ABOVE_NORMAL_ and HIGH_PRIORITY_CLASS; never REALTIME_PRIORITY_CLASS (0x100)
_PRIORITY_NAME: Final[Mapping[int, str]] = MappingProxyType(
    {
        0x40: "idle",
        0x4000: "below_normal",
        0x20: "normal",
        0x8000: "above_normal",
        0x80: "high",
        0x100: "realtime",
    }
)
_PROCESS_SET_INFORMATION: Final = 0x0200
_PROCESS_QUERY_LIMITED_INFORMATION: Final = 0x1000


class _PriorityApi:
    """The five kernel32 functions of the priority code, with exact prototypes (Windows only).

    Any object with these attributes and ``get_last_error()`` can stand in for it in tests.
    """

    def __init__(self) -> None:
        kernel32: Any = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        # HANDLE WINAPI GetCurrentProcess(void); a pseudo handle that needs no CloseHandle.
        kernel32.GetCurrentProcess.argtypes = ()
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        # HANDLE WINAPI OpenProcess(DWORD access, BOOL inherit, DWORD pid); NULL on failure.
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        # BOOL WINAPI SetPriorityClass(HANDLE, DWORD); 0 on failure.
        kernel32.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.SetPriorityClass.restype = wintypes.BOOL
        # DWORD WINAPI GetPriorityClass(HANDLE); 0 on failure.
        kernel32.GetPriorityClass.argtypes = (wintypes.HANDLE,)
        kernel32.GetPriorityClass.restype = wintypes.DWORD
        # BOOL WINAPI CloseHandle(HANDLE)
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        self.GetCurrentProcess = kernel32.GetCurrentProcess
        self.OpenProcess = kernel32.OpenProcess
        self.SetPriorityClass = kernel32.SetPriorityClass
        self.GetPriorityClass = kernel32.GetPriorityClass
        self.CloseHandle = kernel32.CloseHandle

    @staticmethod
    def get_last_error() -> int:
        return int(ctypes.get_last_error())


def _read_class(api: Any, handle: Any) -> str:
    code = int(api.GetPriorityClass(handle))
    if code == 0:
        raise OSError(api.get_last_error(), "GetPriorityClass failed")
    return _PRIORITY_NAME.get(code, f"other_0x{code:X}")


def process_priority(pid: int | None = None, *, library: Any = None) -> str:
    """The priority class in force for a process: ``normal``, ``above_normal``, ``high`` ...

    ``pid`` None means this process. Off Windows the answer is ``not_applicable``; if the class
    cannot be read it is ``unknown``. ``library`` is for tests: an object with
    ``GetCurrentProcess``,
    ``OpenProcess``, ``SetPriorityClass``, ``GetPriorityClass``, ``CloseHandle`` and
    ``get_last_error()``; giving one selects the Windows code path on any system.
    """
    if library is None and not _WINDOWS:
        return NOT_APPLICABLE
    try:
        api = library if library is not None else _PriorityApi()
        if pid is None:
            return _read_class(api, api.GetCurrentProcess())
        handle = api.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            raise OSError(api.get_last_error(), "OpenProcess failed")
        try:
            return _read_class(api, handle)
        finally:
            api.CloseHandle(handle)
    except OSError as exc:
        _log.warning("The priority of process %s cannot be read: %s", pid or "own", exc)
        return UNKNOWN


def set_process_priority(setting: str, *, pid: int | None = None, library: Any = None) -> str:
    """Set a process's priority class from ``server.process_priority``; return what is in force.

    ``pid`` None means this process. ``setting`` is one of ``PRIORITY_SETTINGS``. Off Windows
    nothing is done and the answer is ``not_applicable`` (no ``nice``). Never raises: a failure
    is logged as a warning with its reason, and the class read back afterwards is returned.
    ``library`` is as for ``process_priority``.
    """
    if library is None and not _WINDOWS:
        return NOT_APPLICABLE
    wanted = _PRIORITY_CLASS.get(setting)
    if wanted is None:
        _log.warning("Unknown process priority %r; left unchanged.", setting)
        return process_priority(pid, library=library)
    handle: Any = None
    api: Any = None
    try:
        api = library if library is not None else _PriorityApi()
        if pid is None:
            handle = api.GetCurrentProcess()
        else:
            handle = api.OpenProcess(
                _PROCESS_SET_INFORMATION | _PROCESS_QUERY_LIMITED_INFORMATION, False, pid
            )
            if not handle:
                raise OSError(api.get_last_error(), "OpenProcess failed")
        if not api.SetPriorityClass(handle, wanted):
            raise OSError(api.get_last_error(), "SetPriorityClass failed")
    except OSError as exc:
        _log.warning(
            "The priority of process %s could not be set to %s: %s (error %s)",
            pid or "own",
            setting,
            exc.strerror or exc,
            exc.errno,
        )
    finally:
        if api is not None and pid is not None and handle:
            api.CloseHandle(handle)
    in_force = process_priority(pid, library=library)
    if in_force == setting:
        _log.info("Process %s runs at %s priority.", pid or "own", setting)
    return in_force


# ---------------------------------------------------------------------- suspend and resume

_PROCESS_SUSPEND_RESUME: Final = 0x0800


class _SuspendApi:
    """The four functions of the freeze code, with exact prototypes (Windows only).

    Any object with these attributes and ``get_last_error()`` can stand in for it in tests.
    """

    def __init__(self) -> None:
        kernel32: Any = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        # HANDLE WINAPI OpenProcess(DWORD access, BOOL inherit, DWORD pid); NULL on failure.
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        # BOOL WINAPI CloseHandle(HANDLE)
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        ntdll: Any = ctypes.WinDLL("ntdll")  # type: ignore[attr-defined]
        # NTSTATUS NTAPI NtSuspendProcess(HANDLE) and NtResumeProcess(HANDLE); 0 is success.
        ntdll.NtSuspendProcess.argtypes = (wintypes.HANDLE,)
        ntdll.NtSuspendProcess.restype = wintypes.LONG
        ntdll.NtResumeProcess.argtypes = (wintypes.HANDLE,)
        ntdll.NtResumeProcess.restype = wintypes.LONG
        self.OpenProcess = kernel32.OpenProcess
        self.CloseHandle = kernel32.CloseHandle
        self.NtSuspendProcess = ntdll.NtSuspendProcess
        self.NtResumeProcess = ntdll.NtResumeProcess

    @staticmethod
    def get_last_error() -> int:
        return int(ctypes.get_last_error())


def _windows_stop_or_continue(pid: int, *, suspend: bool, library: Any) -> None:
    api = library if library is not None else _SuspendApi()
    verb = "suspend" if suspend else "resume"
    handle = api.OpenProcess(_PROCESS_SUSPEND_RESUME, False, pid)
    if not handle:
        error = api.get_last_error()
        raise OSError(error, f"the process cannot be opened to {verb} it (Windows error {error})")
    try:
        function = api.NtSuspendProcess if suspend else api.NtResumeProcess
        status = int(function(handle))
        if status != 0:
            raise OSError(
                0, f"Windows refused to {verb} the process (status 0x{status & 0xFFFFFFFF:08X})"
            )
    finally:
        api.CloseHandle(handle)


def _posix_stop_or_continue(pid: int, *, suspend: bool) -> None:
    verb = "suspend" if suspend else "resume"
    sig = signal.SIGSTOP if suspend else signal.SIGCONT  # type: ignore[attr-defined]
    try:
        os.kill(pid, sig)
    except ProcessLookupError as exc:
        raise OSError(exc.errno, "there is no such process") from exc
    except PermissionError as exc:
        raise OSError(exc.errno, f"permission to {verb} the process was refused") from exc


def _one_other_process(pid: int) -> None:
    """Refuse a process id that does not name exactly one other process.

    On POSIX a signal to pid 0 goes to the caller's whole process group and to -1 to every
    process the caller may signal: freezing "pid 0" would stop the caller itself, its shell and
    everything started from it. Freezing oneself can never be undone by oneself either.
    """
    if pid <= 0:
        raise OSError(f"{pid} is not the id of a process")
    if pid == os.getpid():
        raise OSError("a process cannot freeze itself")


def suspend_process(pid: int, *, library: Any = None) -> None:
    """Freeze every thread of a process, as a whole; ``resume_process`` lets it run again.

    Windows: ``NtSuspendProcess`` on a handle opened with ``PROCESS_SUSPEND_RESUME``. Elsewhere:
    ``SIGSTOP``. Raises ``OSError`` with a plain reason. ``library`` is for tests, as for
    ``process_priority``: giving one selects the Windows code path on any system.
    """
    _one_other_process(pid)
    if library is None and not _WINDOWS:
        _posix_stop_or_continue(pid, suspend=True)
    else:
        _windows_stop_or_continue(pid, suspend=True, library=library)


def resume_process(pid: int, *, library: Any = None) -> None:
    """Let a process frozen by ``suspend_process`` run again (``NtResumeProcess``, ``SIGCONT``)."""
    _one_other_process(pid)
    if library is None and not _WINDOWS:
        _posix_stop_or_continue(pid, suspend=False)
    else:
        _windows_stop_or_continue(pid, suspend=False, library=library)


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


_RELEASE_EVENTS: Final = frozenset({CTRL_CLOSE_EVENT, CTRL_LOGOFF_EVENT, CTRL_SHUTDOWN_EVENT})
RELEASE_HANDLER_WAIT_S: Final = 3.0


def install_release_handlers(
    request_release: Callable[[], None],
    wait_done: Callable[[float], bool],
) -> Callable[..., None]:
    """While a process is frozen, route every request to end this tool to ``request_release``.

    ``tools.md`` 10. ``SIGINT`` (Ctrl+C) on every system, and ``SIGTERM`` and ``SIGHUP`` on POSIX,
    call ``request_release()`` and nothing else: the tool is not interrupted. On Windows the
    close, log-off and shutdown console events call it and then block until ``wait_done(3.0)``
    returns, because Windows ends the process as soon as the handler returns. Call from the main
    thread. Returns a function that puts the previous handlers back (on Windows the console
    handler stays registered but answers False at once, so the default handling applies again).
    """
    previous: dict[int, Any] = {}

    def on_signal(_signum: int, _frame: Any) -> None:
        request_release()

    names = ["SIGINT"] if _WINDOWS else ["SIGINT", "SIGTERM", "SIGHUP"]
    for name in names:
        signum = getattr(signal, name, None)
        if signum is not None:
            previous[signum] = signal.signal(signum, on_signal)
    active = [True]
    if _WINDOWS:

        def handle(event: int) -> bool:
            if not active[0] or event not in _RELEASE_EVENTS:
                return False
            try:
                request_release()
                wait_done(RELEASE_HANDLER_WAIT_S)
            except Exception:  # noqa: BLE001 - nothing may escape into the handler thread
                _log.exception("the release could not be requested for a console event")
            return True

        _register_console_handler(handle)

    def restore(*, process_is_ending: bool = False) -> None:
        """Put the previous handlers back. ``process_is_ending``: the caller is about to leave
        the process, so an interrupt is ignored from here on instead: a Ctrl+C that arrives
        while the interpreter shuts down would otherwise print a traceback of its own."""
        active[0] = False
        for signum, handler in previous.items():
            if process_is_ending and signum == signal.SIGINT:
                signal.signal(signum, signal.SIG_IGN)
            else:
                signal.signal(signum, handler)

    return restore


# -------------------------------------------------------------------- this process's figures
#
# What ``backend.core.procstat`` samples. Each function returns ``None`` where the platform
# cannot answer (the wrong operating system) or the call fails (the cause goes to the debug log);
# none raises. Linux and Windows readers both live here: this module is everything that differs
# by operating system.


def proc_status_figures() -> tuple[int | None, int | None, int | None] | None:
    """Linux: ``(resident bytes, peak resident bytes, threads)`` from one read of
    ``/proc/self/status``. A figure the file lacks, or that was not reached when the read failed,
    is ``None``; ``None`` altogether when this is not Linux."""
    if not sys.platform.startswith("linux"):
        return None
    rss_bytes: int | None = None
    peak_rss_bytes: int | None = None
    threads: int | None = None
    try:
        with Path("/proc/self/status").open(encoding="utf-8") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                if key == "VmRSS":
                    rss_bytes = int(rest.split()[0]) * 1024
                elif key == "VmHWM":
                    peak_rss_bytes = int(rest.split()[0]) * 1024
                elif key == "Threads":
                    threads = int(rest.split()[0])
    except (OSError, ValueError, IndexError) as error:
        _log.debug("/proc/self/status could not be read: %r", error)
    return (rss_bytes, peak_rss_bytes, threads)


def open_fd_count() -> int | None:
    """Linux: the open file descriptors of this process; ``None`` if unreadable or not Linux."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        # The listing itself holds one descriptor open while it runs: not ours.
        return max(sum(1 for _ in Path("/proc/self/fd").iterdir()) - 1, 0)
    except OSError as error:
        _log.debug("/proc/self/fd could not be listed: %r", error)
        return None


class _ProcessApi:
    """The Windows API as used here, bound once (``ctypes`` against kernel32 only)."""

    def __init__(self) -> None:
        self.ctypes = ctypes
        self.dll = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
        dll = self.dll

        class MemoryCounters(ctypes.Structure):  # PROCESS_MEMORY_COUNTERS_EX
            _fields_ = (
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t),
            )

        class ThreadEntry(ctypes.Structure):  # THREADENTRY32
            _fields_ = (
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ThreadID", wintypes.DWORD),
                ("th32OwnerProcessID", wintypes.DWORD),
                ("tpBasePri", wintypes.LONG),
                ("tpDeltaPri", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
            )

        self.MemoryCounters = MemoryCounters
        self.ThreadEntry = ThreadEntry
        dll.GetCurrentProcess.restype = wintypes.HANDLE
        dll.GetCurrentProcess.argtypes = []
        dll.GetCurrentProcessId.restype = wintypes.DWORD
        dll.GetCurrentProcessId.argtypes = []
        dll.K32GetProcessMemoryInfo.restype = wintypes.BOOL
        dll.K32GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(MemoryCounters),
            wintypes.DWORD,
        ]
        dll.GetProcessHandleCount.restype = wintypes.BOOL
        dll.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        dll.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        dll.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        dll.Thread32First.restype = wintypes.BOOL
        dll.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
        dll.Thread32Next.restype = wintypes.BOOL
        dll.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(ThreadEntry)]
        dll.CloseHandle.restype = wintypes.BOOL
        dll.CloseHandle.argtypes = [wintypes.HANDLE]
        self.invalid_handle = ctypes.c_void_p(-1).value
        self.pid = int(dll.GetCurrentProcessId())

    def memory(self) -> tuple[int, int, int]:
        """(working set, its peak, private bytes) of this process."""
        counters = self.MemoryCounters()
        counters.cb = self.ctypes.sizeof(counters)
        if not self.dll.K32GetProcessMemoryInfo(
            self.dll.GetCurrentProcess(), self.ctypes.byref(counters), counters.cb
        ):
            raise OSError(self.ctypes.get_last_error(), "K32GetProcessMemoryInfo failed")
        return (
            int(counters.WorkingSetSize),
            int(counters.PeakWorkingSetSize),
            int(counters.PrivateUsage),
        )

    def handles(self) -> int:
        """Open handles of this process."""
        value = wintypes.DWORD()
        if not self.dll.GetProcessHandleCount(
            self.dll.GetCurrentProcess(), self.ctypes.byref(value)
        ):
            raise OSError(self.ctypes.get_last_error(), "GetProcessHandleCount failed")
        return int(value.value)

    def threads(self) -> int:
        """The operating system's threads of this process (a snapshot of every thread)."""
        snapshot = self.dll.CreateToolhelp32Snapshot(0x00000004, 0)  # TH32CS_SNAPTHREAD
        if snapshot is None or snapshot == self.invalid_handle:
            raise OSError(self.ctypes.get_last_error(), "CreateToolhelp32Snapshot failed")
        try:
            entry = self.ThreadEntry()
            entry.dwSize = self.ctypes.sizeof(entry)
            count = 0
            more = self.dll.Thread32First(snapshot, self.ctypes.byref(entry))
            while more:
                if entry.th32OwnerProcessID == self.pid:
                    count += 1
                entry.dwSize = self.ctypes.sizeof(entry)
                more = self.dll.Thread32Next(snapshot, self.ctypes.byref(entry))
            return count
        finally:
            self.dll.CloseHandle(snapshot)


_process_api: _ProcessApi | None = None


def _process_figures_api() -> _ProcessApi | None:
    """The bound Windows process API, bound once on first use; ``None`` if it cannot be bound."""
    global _process_api  # noqa: PLW0603 - bound once, on the first sample
    if not _WINDOWS:
        return None
    try:
        if _process_api is None:
            _process_api = _ProcessApi()
    except (OSError, AttributeError, ImportError) as error:
        _log.debug("the Windows process API could not be bound: %r", error)
        return None
    return _process_api


def windows_memory() -> tuple[int, int, int] | None:
    """Windows: ``(working set, its peak, private bytes)`` of this process; ``None`` if the call
    fails or this is not Windows."""
    api = _process_figures_api()
    if api is None:
        return None
    try:
        return api.memory()
    except (OSError, AttributeError) as error:
        _log.debug("K32GetProcessMemoryInfo failed: %r", error)
        return None


def windows_handle_count() -> int | None:
    """Windows: the open handles of this process; ``None`` if the call fails or not Windows."""
    api = _process_figures_api()
    if api is None:
        return None
    try:
        return api.handles()
    except (OSError, AttributeError) as error:
        _log.debug("GetProcessHandleCount failed: %r", error)
        return None


def windows_thread_count() -> int | None:
    """Windows: the operating system's threads of this process; ``None`` if the call fails or
    this is not Windows."""
    api = _process_figures_api()
    if api is None:
        return None
    try:
        return api.threads()
    except (OSError, AttributeError) as error:
        _log.debug("the thread snapshot failed: %r", error)
        return None
