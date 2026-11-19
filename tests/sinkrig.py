"""Stand-ins for the tests that reach inside the core's motion sink (BOARD.md ruling 112(d)).

The fence of ruling 83 orders a ``ServoJ`` that a stalled motion thread is about to write against
the ``ResetRobot()`` of a fault latch. That stall cannot be produced through the core's commands,
the API or the fake robot, so these tests drive the sink (``_StampedSink``) as a unit:

- ``StandInMotionClient`` takes the place of the motion connection. It records every write with
  the moment it completed, and a write can be held inside the client (as a socket write that
  takes time) until the test lets it go.
- ``GatedLock`` takes the place of the sink's lock. A thread the test names waits at its door
  until the test opens it, so the order in which two threads reach the lock is chosen by the
  test, and the test can see whether a thread found the lock held.

All times are ``time.perf_counter_ns()``, the clock the sink stamps with.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

WAIT_S = 5.0  # safety bound of every wait on an event here; never a pacing interval


@dataclass(frozen=True)
class Write:
    """One command the stand-in client wrote, and when (thread, start and end of the write)."""

    command: str
    thread: str
    start_ns: int
    end_ns: int


@dataclass
class StandInMotionClient:
    """The motion connection as the sink sees it (``send``, ``drain``, ``is_connected``).

    ``hold_writes`` makes every write wait inside the client: it sets ``writing`` and waits for
    ``release``. ``yield_in_write`` gives up the interpreter in the middle of every write, as a
    socket write does in its system call, so another thread can run while a write is under way.
    """

    yield_in_write: bool = False
    hold_writes: bool = False
    writes: list[Write] = field(default_factory=list)
    writing: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)
    _guard: threading.Lock = field(default_factory=threading.Lock)

    @property
    def is_connected(self) -> bool:
        return True

    def send(self, command: str) -> None:
        start_ns = time.perf_counter_ns()
        if self.hold_writes:
            self.writing.set()
            if not self.release.wait(WAIT_S):
                raise AssertionError("the test never released a held write")
        if self.yield_in_write:
            time.sleep(0)
        end_ns = time.perf_counter_ns()
        with self._guard:
            self.writes.append(Write(command, threading.current_thread().name, start_ns, end_ns))

    def drain(self) -> tuple[Any, ...]:
        return ()

    def count(self) -> int:
        with self._guard:
            return len(self.writes)

    def last(self) -> Write | None:
        with self._guard:
            return self.writes[-1] if self.writes else None


class GatedLock:
    """A stand-in for the sink's ``threading.Lock`` (it is used only as a context manager).

    For a thread named with ``gate(name)``, entering waits until ``open(name)``; then the thread
    tries the real lock without blocking and, if that fails, sets ``blocked[name]`` before it
    waits for the lock. ``entered[name]`` is set once it holds the lock. Other threads take the
    lock directly.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._gates: dict[str, threading.Event] = {}
        self.arrived: dict[str, threading.Event] = {}
        self.blocked: dict[str, threading.Event] = {}
        self.entered: dict[str, threading.Event] = {}

    def gate(self, name: str) -> None:
        self._gates[name] = threading.Event()
        self.arrived[name] = threading.Event()
        self.blocked[name] = threading.Event()
        self.entered[name] = threading.Event()

    def open(self, name: str) -> None:
        self._gates[name].set()

    def __enter__(self) -> GatedLock:
        name = threading.current_thread().name
        gate = self._gates.get(name)
        if gate is not None:
            self.arrived[name].set()
            if not gate.wait(WAIT_S):
                raise AssertionError(f"the test never opened the gate of {name}")
            if not self._lock.acquire(blocking=False):
                self.blocked[name].set()
                self._lock.acquire()
            self.entered[name].set()
        else:
            self._lock.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self._lock.release()


class Worker:
    """A named thread that runs one call; keeps its result, its exception and when it returned."""

    def __init__(self, name: str, call: Any) -> None:
        self.result: Any = None
        self.error: BaseException | None = None
        self.returned_ns: int | None = None
        self.done = threading.Event()
        self._call = call
        self.thread = threading.Thread(target=self._run, name=name, daemon=True)

    def _run(self) -> None:
        try:
            self.result = self._call()
        except BaseException as exc:  # noqa: BLE001 - handed to the test, which re-raises it
            self.error = exc
        finally:
            self.returned_ns = time.perf_counter_ns()
            self.done.set()

    def start(self) -> Worker:
        self.thread.start()
        return self

    def join(self) -> Any:
        self.thread.join(WAIT_S)
        assert not self.thread.is_alive(), f"{self.thread.name} did not finish"
        if self.error is not None:
            raise self.error
        return self.result


def wait_event(event: threading.Event, what: str) -> None:
    """Wait for ``event`` (a condition the test is sure will come), failing after ``WAIT_S``."""
    assert event.wait(WAIT_S), f"timed out waiting for {what}"


STALL_MAX_S = 10.0  # the longest any stand-in below holds a thread if a test never lets it go


class StallingSink:
    """Takes the place of the motion loop's sink (``MotionLoop._sink``) and passes every call on
    to the core's real sink. Once ``arm()`` is called, the next ``send`` stops the motion thread
    right before it reaches the real sink (the tick has read its mailbox and computed its
    target) until ``release`` is set: a motion thread that hangs in the middle of a tick with
    its stream active. The core's own reference to its sink is untouched.

    ``command`` is the command the stalled send carries; ``stalled_ns`` and ``released_ns`` are
    when the thread stopped and went on.
    """

    def __init__(self, real: Any) -> None:
        self.real = real
        self.stalled = threading.Event()
        self.release = threading.Event()
        self.command: str | None = None
        self.stalled_ns: int | None = None
        self.released_ns: int | None = None
        self._armed = False
        self._guard = threading.Lock()

    def arm(self) -> None:
        with self._guard:
            self._armed = True

    @property
    def is_connected(self) -> bool:
        return bool(self.real.is_connected)

    def drain(self) -> Any:
        return self.real.drain()

    def send(self, command: str) -> None:
        with self._guard:
            stall, self._armed = self._armed, False
        if stall:
            self.command = command
            self.stalled_ns = time.perf_counter_ns()
            self.stalled.set()
            self.release.wait(STALL_MAX_S)  # a bound only; the test releases it
            self.released_ns = time.perf_counter_ns()
        self.real.send(command)


class Gate:
    """Wraps a no-argument method of the core (the supervisor's Stop step): once armed, the next
    call stops until ``release`` is set, then runs the real method. Holding the supervisor's
    first step holds its whole cycle."""

    def __init__(self, real: Any) -> None:
        self.real = real
        self.entered = threading.Event()
        self.release = threading.Event()
        self._armed = False
        self._guard = threading.Lock()

    def arm(self) -> None:
        with self._guard:
            self._armed = True

    def __call__(self) -> None:
        with self._guard:
            hold, self._armed = self._armed, False
        if hold:
            self.entered.set()
            self.release.wait(STALL_MAX_S)  # a bound only; the test releases it
        self.real()
