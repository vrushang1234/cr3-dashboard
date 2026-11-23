"""The soak harness's own fault injector, for proving that each kind of S1 criterion can fail.

Python imports this at start-up when its folder is on ``PYTHONPATH`` (`tests/soakutil.child_env`
puts it there for the server child). It does nothing unless ``SOAK_INJECT`` is set, and then only
in the server process itself (``python -m backend.api``), never in the fake robots it starts. No
product file is edited: the leak is made from outside the product's code, inside its process.

``SOAK_INJECT`` is ``kind:value``:

    memory:<MB per minute>     keep allocating (and touching) memory
    threads:<seconds>          start a thread that never ends every <seconds>
    sockets:<seconds>          open a socket and never close it every <seconds>
    logfile:<MB per minute>    append to <SOAK_INJECT_DIR>/data/logs/leak.log
    samethreads:<seconds>      as threads, but every thread has the same name
    exit_slow:<seconds>        (S3) the process ends that many seconds late
    exit_child:<ignored>       (S3) a child process named like a fake robot outlives the server
    drift:<ppm per minute>     make this process's `perf_counter` run slow, more every minute, so
                               the loops that pace themselves by it run late by that much

The network guard's own start-up hook is chained, so the server stays on localhost.
"""

# ruff: noqa: PLC0415, ARG005, ARG001
import importlib.util
import os
import sys
import threading
import time
from pathlib import Path

_GUARD = Path(__file__).resolve().parent.parent.parent / "netguard_site" / "sitecustomize.py"
if _GUARD.is_file():
    _spec = importlib.util.spec_from_file_location("_soak_guard_site", _GUARD)
    if _spec is not None and _spec.loader is not None:
        _spec.loader.exec_module(importlib.util.module_from_spec(_spec))


def _is_server() -> bool:
    argv = list(getattr(sys, "orig_argv", []))
    return "backend.api" in argv


def _start(spec: str) -> None:
    kind, _, text = spec.partition(":")
    value = float(text) if text else 1.0
    held: list[object] = []

    def loop(step_s: float, action) -> None:  # type: ignore[no-untyped-def]
        def run() -> None:
            n = 0
            nxt = time.perf_counter() + step_s
            while True:
                while time.perf_counter() < nxt:
                    time.sleep(0.05)
                nxt += step_s
                n += 1
                action(n)

        threading.Thread(target=run, name="soak-injector", daemon=True).start()

    if kind == "memory":
        chunk = max(int(value * 1024 * 1024 / 60.0), 1)  # per second
        loop(1.0, lambda n: held.append(bytearray(b"x" * chunk)))
    elif kind == "threads":
        loop(
            value,
            lambda n: threading.Thread(
                target=lambda: threading.Event().wait(), name=f"leak-{n}", daemon=True
            ).start(),
        )
    elif kind == "samethreads":  # a thread per interval, all with the same name
        loop(
            value,
            lambda n: threading.Thread(
                target=lambda: threading.Event().wait(), name="leak", daemon=True
            ).start(),
        )
    elif kind == "exit_slow":  # S3: the process takes <value> seconds longer to end
        import atexit

        atexit.register(lambda: time.sleep(value))
    elif kind == "exit_child":  # S3: a child process (named like a fake robot) outlives the server
        import atexit
        import subprocess

        atexit.register(
            lambda: subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)", "backend.sim"],
                start_new_session=True,
            )
        )
    elif kind == "sockets":
        import socket

        loop(value, lambda n: held.append(socket.socket()))
    elif kind == "logfile":
        folder = Path(os.environ.get("SOAK_INJECT_DIR", ".")) / "data" / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        line = ("leak " * 200 + "\n").encode("ascii")
        per_second = max(int(value * 1024 * 1024 / 60.0 / len(line)), 1)

        def write(n: int) -> None:
            with (folder / "leak.log").open("ab") as handle:
                handle.write(line * per_second)

        loop(1.0, write)
    elif kind == "drift":
        real, real_ns = time.perf_counter, time.perf_counter_ns
        began, began_ns = real(), real_ns()
        rate_per_s = value * 1e-6 / 60.0  # the slow-down grows by this much every second

        def lost(elapsed_s: float) -> float:  # the integral of rate_per_s * t
            return 0.5 * rate_per_s * elapsed_s * elapsed_s

        def slow() -> float:
            elapsed = real() - began
            return began + elapsed - lost(elapsed)

        def slow_ns() -> int:
            elapsed = (real_ns() - began_ns) / 1e9
            return int(began_ns + (elapsed - lost(elapsed)) * 1e9)

        time.perf_counter = slow
        time.perf_counter_ns = slow_ns


_SPEC = os.environ.get("SOAK_INJECT", "")
if _SPEC and _is_server():
    _start(_SPEC)


def _start_stall_watch(setting: str) -> None:
    """``SOAK_STALLS`` (a diagnostic, off by default, `tests/soak/threadstalls.py`): ``1`` writes
    ``stalls.json`` in the run's work folder, anything else is the file to write."""
    path = Path(__file__).resolve().parent.parent / "threadstalls.py"
    spec = importlib.util.spec_from_file_location("_soak_threadstalls", path)
    if spec is None or spec.loader is None:
        return
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    folder = os.environ.get("SOAK_INJECT_DIR")
    target = Path(folder) / "stalls.json" if setting == "1" and folder else Path(setting)
    module.start(target)


_STALLS = os.environ.get("SOAK_STALLS", "")
if _STALLS and _is_server():
    _start_stall_watch(_STALLS)
