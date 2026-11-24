"""The one allocator of TCP ports for tests that hand a port to another process (or keep one
closed on purpose).

Why not "bind port 0, read the number, close": between the close and the child's bind, any other
process can be given the same number, as the source port of an outgoing connection or by another
``bind`` to port 0. Eight xdist workers, other pytest runs and other checkouts (several agents
run tests on one machine) do both all the time.

What a port from here guarantees
--------------------------------
1. It lies in ``PORT_FIRST``..``PORT_LAST`` (20000..29999), below every range an operating
   system uses for ``bind`` to port 0 and for outgoing connections: Linux 32768..60999 (its
   default; ``/proc/sys/net/ipv4/ip_local_port_range`` is read when it exists and whatever it
   says is stayed out of), Windows and macOS 49152..65535. It also stays clear of the fake
   robots' 30008..30010 and of the well-known development ports below 20000.
2. No other process that uses this module is handed it while its claim stands. A claim is one
   file, ``<port>``, in ``claim_dir()`` (under the system temporary directory, not a test's
   ``tmp_path``, so that every worker, run and checkout shares it), created with an atomic
   exclusive create (``O_CREAT | O_EXCL``). It holds the claimant's pid and start time.
3. It was bound on 127.0.0.1 (without ``SO_REUSEADDR``) at the moment it was handed out, and
   released again for the child to bind. A port something foreign holds, or that is in
   TIME_WAIT, is skipped (and its claim dropped).

When a claim ends
-----------------
At the claimant's exit (an ``atexit`` hook), or earlier by ``release_port``. A claim left by a
process that was killed is **stale** when its pid is no longer a live process or is a live
process that started at another time than the claim says (the pid was reused); an unreadable or
empty claim file is stale once it is older than ``UNREADABLE_CLAIM_AGE_S`` (it may be being
written). A stale claim is reclaimed under a short-lived exclusive ``<port>.reclaim`` file, so
that two reclaimers cannot both win and a live claim is never deleted. Liveness never uses
``os.kill(pid, 0)`` on Windows (there it terminates the process): Windows asks
``OpenProcess`` / ``GetExitCodeProcess``.

Times use ``time.perf_counter``; the claim files' ages use the files' modification times against
the system clock because they are compared across processes.
"""

from __future__ import annotations

import atexit
import contextlib
import ctypes
import os
import random
import socket
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path

PORT_FIRST = 20000
PORT_LAST = 29999
CLAIM_DIR_NAME = "cr3-test-ports"
CLAIM_DIR_ENV = "CR3_TEST_PORT_DIR"
UNREADABLE_CLAIM_AGE_S = 10.0
RECLAIM_LOCK_AGE_S = 10.0
LINUX_RANGE_FILE = Path("/proc/sys/net/ipv4/ip_local_port_range")

_lock = threading.Lock()
_mine: dict[Path, str] = {}  # claim file -> the text this process wrote
_hook_installed = False


def claim_dir() -> Path:
    """The folder of the claim files (created); ``CR3_TEST_PORT_DIR`` overrides it for tests."""
    override = os.environ.get(CLAIM_DIR_ENV)
    folder = Path(override) if override else Path(tempfile.gettempdir()) / CLAIM_DIR_NAME
    folder.mkdir(parents=True, exist_ok=True)
    if not override:
        with contextlib.suppress(OSError):
            folder.chmod(0o777)  # shared by every user's test runs on the machine
    return folder


def os_ephemeral_range() -> tuple[int, int] | None:
    """The Linux range for ``bind`` to port 0 and outgoing connections, or None elsewhere."""
    try:
        low, high = LINUX_RANGE_FILE.read_text(encoding="utf-8").split()
        return int(low), int(high)
    except OSError, ValueError:
        return None


def usable_range() -> tuple[int, int]:
    """``PORT_FIRST``..``PORT_LAST`` clipped to stay below the Linux ephemeral range."""
    first, last = PORT_FIRST, PORT_LAST
    ephemeral = os_ephemeral_range()
    if ephemeral is not None and ephemeral[0] <= last:
        last = ephemeral[0] - 1
    if last < first:
        raise RuntimeError(
            f"the operating system's port range {ephemeral} leaves no port at or above "
            f"{PORT_FIRST} for tests"
        )
    return first, last


# -- who is alive ----------------------------------------------------------------------------


def _start_token(pid: int) -> str | None:
    """Something that differs between two processes with the same pid: the start time. None if
    it cannot be read (then liveness alone decides)."""
    if sys.platform.startswith("linux"):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            return stat.rsplit(")", 1)[1].split()[19]  # field 22, starttime
        except OSError, IndexError:
            return None
    if sys.platform == "win32":
        return _windows_process_facts(pid)[1]
    return None


def _windows_process_facts(pid: int) -> tuple[bool, str | None]:
    """(alive, creation time) of a pid on Windows, by ``OpenProcess``; never signals it."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False, None
    try:
        code = wintypes.DWORD()
        alive = bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        times = [wintypes.FILETIME() for _ in range(4)]
        token = None
        if kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            token = str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
        return alive, token
    finally:
        kernel32.CloseHandle(handle)


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        return _windows_process_facts(pid)[0]
    if sys.platform.startswith("linux"):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        except OSError:
            return False
        return stat.rsplit(")", 1)[1].split()[0] != "Z"  # a zombie is dead
    try:
        os.kill(pid, 0)  # POSIX only: a signal 0 only checks
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _claim_text() -> str:
    return f"{os.getpid()} {_start_token(os.getpid()) or '-'}\n"


def claim_is_stale(path: Path) -> bool:
    """True if the claim file's claimant is gone (see the module docstring)."""
    try:
        text = path.read_text(encoding="utf-8")
        age_s = time.time() - path.stat().st_mtime
    except OSError:
        return False  # gone or unreadable right now: not ours to decide
    parts = text.split()
    if len(parts) != 2 or not parts[0].isdigit():
        return age_s > UNREADABLE_CLAIM_AGE_S
    pid, token = int(parts[0]), parts[1]
    if not pid_alive(pid):
        return True
    now_token = _start_token(pid)
    return token != "-" and now_token is not None and now_token != token


# -- claiming ---------------------------------------------------------------------------------


def _create_claim(path: Path) -> bool:
    """Atomic exclusive create of the claim file; True if this process now holds it."""
    text = _claim_text()
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    _mine[path] = text
    _install_exit_hook()
    return True


def _try_claim(port: int, folder: Path) -> bool:
    path = folder / str(port)
    if _create_claim(path):
        return True
    if not claim_is_stale(path):
        return False
    lock = folder / f"{port}.reclaim"
    try:
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666))
    except FileExistsError:
        with contextlib.suppress(OSError):
            if time.time() - lock.stat().st_mtime > RECLAIM_LOCK_AGE_S:
                lock.unlink()  # a reclaimer died holding it
        return False
    try:
        if claim_is_stale(path):  # again, now that nobody else can be reclaiming it
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
        return _create_claim(path)
    finally:
        with contextlib.suppress(OSError):
            lock.unlink()


def _unclaim(path: Path) -> None:
    text = _mine.pop(path, None)
    if text is None or not text.startswith(f"{os.getpid()} "):
        return  # not held, or inherited by a forked child: the parent's claim is not ours
    with contextlib.suppress(OSError):
        if path.read_text(encoding="utf-8") == text:  # never delete another process's claim
            path.unlink()


def _release_all() -> None:
    with _lock:
        for path in list(_mine):
            _unclaim(path)


def _install_exit_hook() -> None:
    global _hook_installed  # noqa: PLW0603
    if not _hook_installed:
        atexit.register(_release_all)
        _hook_installed = True


def _bindable(port: int) -> bool:
    """Bind 127.0.0.1:port and release it at once; False if something holds it."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def free_port() -> int:
    """A port for another process to bind, claimed for this process until it exits or calls
    ``release_port``. Raises ``RuntimeError`` if the whole range is taken."""
    first, last = usable_range()
    size = last - first + 1
    folder = claim_dir()
    start = random.randrange(size)
    with _lock:
        for step in range(size):
            port = first + (start + step) % size
            if not _try_claim(port, folder):
                continue
            if _bindable(port):
                return port
            _unclaim(folder / str(port))  # foreign: skip it
    raise RuntimeError(f"no free port in {first}..{last}")


def free_ports(count: int) -> list[int]:
    """``count`` distinct ports, as ``free_port`` hands them out."""
    return [free_port() for _ in range(count)]


def release_port(port: int) -> None:
    """End this process's claim on ``port`` before the process exits (a no-op if not held)."""
    with _lock:
        _unclaim(claim_dir() / str(port))
