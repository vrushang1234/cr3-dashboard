"""The end-effector manager (gripper.md 1 to 9; M6 section 7).

One manager per robot with an end effector, run by the ordinary thread ``cr3-ee-<id>``. It owns
no socket: every Modbus exchange is one dashboard job, handed to the core through a
``RegisterLink`` (core.md 4.4), and the manager waits for its outcome on its own thread.

**Nothing is sent before ``connect``** (BOARD.md ruling 117(a)), and after a lost link, a
power-off or a failure nothing is sent until ``connect`` is called again; the one exception is
the ``ModbusClose`` of a master this manager created itself. One exchange is made per ``cycle``
at most, and none while ``may_exchange`` is false; no write is started while the Stop latch is
set, and none is ever built for a register or value that ``backend.robot.dh_ag145`` refuses.
Stop, ``halt``, disable, the idle timer and shutdown never reach a write here: the only thing
the core asks of the manager at shutdown is ``release``, which sends one ``ModbusClose``.

``connect``, ``home``, ``move`` and ``set_force`` are called under the core's state lock: they
take the manager's own lock for a few microseconds, put the request in the mailbox and return.
The manager publishes its own ``end_effector`` events and calls ``publish`` from its own thread
whenever its view changes, never while it holds its lock. It writes the direction confirmation
(gripper.md 5) from its own thread.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Generator, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal, Protocol

from backend import __version__
from backend.core.config import EndEffectorConfig
from backend.core.drivers import EndEffectorDriver
from backend.core.errors import StorageError
from backend.core.events import EventBus, EventLevel
from backend.core.snapshot import EndEffectorView
from backend.core.storage import read_versioned, write_atomic
from backend.robot import dh_ag145

__all__ = [
    "COMMS_REASONS",
    "CONNECT_TIMEOUT_S",
    "EE_EXCHANGE_WAIT_S",
    "EE_WAKE_SLICE_S",
    "END_BAND_PERMILLE",
    "FAILURES_TO_DOWN",
    "HOME_FAILURE_REASONS",
    "HOME_START_TIMEOUT_S",
    "HOME_TIMEOUT_S",
    "MOVE_MIN_INTERVAL_S",
    "POLL_ACTIVE_S",
    "POLL_IDLE_S",
    "EndEffectorFacts",
    "EndEffectorManager",
    "ExchangeOrigin",
    "ExchangeOutcome",
    "RegisterLink",
    "confirmation_path",
]

_log = logging.getLogger("cr3.core.end_effector")

COMMS_REASONS: Final = (
    "no_master",
    "no_answer",
    "rejected",
    "timeout",
    "write_not_verified",
    "connect_timeout",
    "link_lost",
    "powered_off",
)  # the last two with comms not_connected
HOME_FAILURE_REASONS: Final = (
    "direction_not_open",
    "rejected",
    "not_started",
    "timeout",
    "no_end",
    "direction_mismatch",
    "comms",
)

# gripper.md 2.
EE_EXCHANGE_WAIT_S: Final = 3.5  # the core gives up on a queued exchange after this
EE_WAKE_SLICE_S: Final = 0.02
POLL_IDLE_S: Final = 0.5
POLL_ACTIVE_S: Final = 0.1
_ACTIVE_AFTER_WRITE_S: Final = 5.0  # POLL_ACTIVE_S applies for this long after any write
FAILURES_TO_DOWN: Final = 3
CONNECT_TIMEOUT_S: Final = 10.0
HOME_START_TIMEOUT_S: Final = 1.5  # provisional
HOME_TIMEOUT_S: Final = 15.0  # provisional
END_BAND_PERMILLE: Final = 50
MOVE_MIN_INTERVAL_S: Final = 0.25

_NS: Final = 1_000_000_000
_IDLE_WAKE_S: Final = 1.0  # nothing to do: the mailbox wakes the thread
_ERROR_BACKOFF_S: Final = 1.0  # after an unexpected error in a cycle
_MASTER_INDICES: Final = range(5)
_EXCHANGE_RING: Final = 100
_FORMAT_VERSION: Final = 1
_STORAGE_KIND: Final = "end_effector"
_STAMP_FORMAT: Final = "%Y%m%dT%H%M%SZ"  # as backend/core/storage.py names a corrupt file
_SET_ASIDE_CODE: Final = "end_effector_confirmation_set_aside"
_NOT_STORED_CODE: Final = "end_effector_confirmation_not_stored"
_WRITE_REJECTED_CODE: Final = "end_effector_write_rejected"

ExchangeOrigin = Literal["operator", "server", "poll"]
_ProcKind = Literal["connect", "home", "move", "force", "poll"]

_COMMS_MESSAGES: Final[Mapping[str, str]] = {
    "no_master": "The robot could not open a connection to the gripper (all its Modbus "
    "connections are in use). Press Connect gripper to try again.",
    "no_answer": "The gripper does not answer. Check its cable and that the arm is powered, "
    "then press Connect gripper.",
    "rejected": "The gripper answered with an error instead of a value. Check its cable and that "
    "the arm is powered, then press Connect gripper.",
    "timeout": "The robot did not answer a gripper request in time, and the dashboard "
    "reconnected to the robot. Check the gripper's cable. Connect gripper can be pressed again "
    "while the arm is disabled or not yet enabled by this dashboard.",
    "write_not_verified": "The gripper did not accept a setting (register {addr}: wrote {v}, "
    "read {r}). Press Connect gripper to try again.",
    "connect_timeout": "The gripper was not connected within {n} seconds. Press Connect "
    "gripper again.",
    "link_lost": "The connection to the robot was interrupted, so the gripper is no longer "
    "connected. Press Connect gripper.",
    "powered_off": "The arm was powered off, so the gripper is no longer connected. Press "
    "Connect gripper when the arm is powered.",
}
_HOME_MESSAGES: Final[Mapping[str, str]] = {
    "direction_not_open": "The gripper is set to home by closing (its register 769 reads {d}). "
    "The dashboard homes only a gripper that opens to find its end. Change that setting with "
    "the maker's software.",
    "rejected": "The gripper refused the homing command.",
    "not_started": "The gripper did not start homing.",
    "timeout": "Homing did not finish in {n} seconds.",
    "no_end": "The gripper stopped at {r} per mille instead of an end of its travel. Remove "
    "anything between the jaws and home again.",
    "direction_mismatch": "The gripper's position register runs the other way from the "
    "configuration (after homing open it reads {r}). Open and Close stay locked. Check the jaws "
    "by eye. Do not press anything else: stop the gripper checks, save diagnostics and report it.",
    "comms": "The gripper stopped answering while it was homing.",
}


@dataclass(frozen=True, slots=True)
class ExchangeOutcome:
    """How one exchange ended (gripper.md 4). ``closed``: the dashboard connection was closed or
    reset by the peer after the write and before a reply, which is a lost link for the manager
    (BOARD.md ruling 130(g)); ``timeout``: no reply within the reply timeout on a connection
    open until then, or a reply that could not be used, which is the exchange's own failure."""

    kind: Literal["ok", "rejected", "timeout", "closed", "unsent"]
    body: str = ""  # the reply body when ok
    error_id: int | None = None  # when rejected


class RegisterLink(Protocol):
    """Carries one exchange as one dashboard job; implemented by the core (T6.11)."""

    def exchange(self, command: str, *, write: bool, origin: ExchangeOrigin) -> ExchangeOutcome:
        """One dashboard job; blocks at most ``EE_EXCHANGE_WAIT_S``; never raises."""
        ...


@dataclass(frozen=True, slots=True)
class EndEffectorFacts:
    """What the manager reads from the core at the start of every cycle."""

    link_up: bool  # the dashboard link is up
    powered: bool  # fresh feedback shows robot_mode not 1 and not 3
    may_exchange: bool  # gripper.md 4: no stream, no Stop sequence in progress
    stop_latched: bool
    session_enabled: bool
    dashboard_connection: int  # the dashboard connection number; a change means the link was lost
    # The core's Stop latch number; it rises with every new latch. A change between two cycles
    # is a latch, even one already cleared (BOARD.md ruling 123(c)).
    stop_latch_number: int = 0
    # The core's number of admitted streams; a change between two cycles is a stream admitted,
    # even one already ended (BOARD.md ruling 130(c)).
    stream_number: int = 0
    shutting_down: bool = False  # the shutdown has begun (ruling 129(a), 130(c))


def confirmation_path(data_dir: Path, robot_id: str, *, simulated: bool) -> Path:
    """``data/state/end-effector/<id>.json``; a simulated robot's under ``sim/`` (gripper.md 5)."""
    directory = Path(data_dir) / "state" / "end-effector"
    if simulated:
        directory = directory / "sim"
    return directory / f"{robot_id}.json"


_NOT_STARTED: Final = ExchangeOutcome("unsent")  # the manager is releasing: nothing starts


@dataclass(frozen=True, slots=True)
class _Request:
    """One exchange a procedure asks for."""

    command: str
    write: bool  # SetHoldRegs
    origin: ExchangeOrigin
    address: int | None = None  # the register written, or the first register read
    count: int = 0  # registers read; 0 when nothing is read
    create: bool = False  # ModbusCreate: the reply carries the master index


@dataclass(frozen=True, slots=True)
class _Wait:
    """A procedure waits until ``until_ns``."""

    until_ns: int


@dataclass(frozen=True, slots=True)
class _Result:
    """An exchange's outcome as a procedure sees it; ``unsent`` never reaches a procedure."""

    kind: Literal["ok", "rejected", "timeout", "lost"]  # lost: the link was lost (130(g))
    values: tuple[int, ...] = ()  # the registers read, or the master index of a create


@dataclass(slots=True)
class _HomeTiming:
    write_ns: int  # when the write of register 256 was started
    allowed_at_write_ns: int  # the manager's exchange-allowed clock at that moment
    seen_start: bool = False  # register 256 has read 1


_Step = _Request | _Wait
_Procedure = Generator[_Step, _Result | None]


class EndEffectorManager:
    """The gripper's master lifecycle, polling, home and move procedures (gripper.md 3 to 9)."""

    def __init__(
        self,
        driver: EndEffectorDriver,
        config: EndEffectorConfig,
        *,
        robot_id: str,
        host: str,
        simulated: bool,
        data_dir: Path,
        link: RegisterLink,
        facts: Callable[[], EndEffectorFacts],
        publish: Callable[[EndEffectorView], None],
        events: EventBus,
        clock_ns: Callable[[], int] = time.perf_counter_ns,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """Build the manager; it sends nothing until ``connect`` and reads no file yet."""
        self._driver = driver
        self._config = config
        self._robot_id = robot_id
        self._host = host
        self._data_dir = Path(data_dir)
        self._link = link
        self._facts = facts
        self._publish = publish
        self._events = events
        self._clock_ns = clock_ns
        self._sleep = sleep
        self._open_at_1000 = config.open_at_1000
        self._path = confirmation_path(self._data_dir, robot_id, simulated=simulated)

        self._lock = threading.Lock()
        self._wake = threading.Event()
        # Guarded by _lock: the view, the mailbox and the masters.
        self._view = EndEffectorView(
            comms="not_connected",
            homed=None,
            grasp=None,
            opening_permille=None,
            target_permille=None,
            force_percent=None,
        )
        self._view_dirty = False
        self._connect_requested_ns: int | None = None
        self._home_requested = False
        self._move_slot: tuple[int, int | None] | None = None
        self._force_request: int | None = None
        self._active: _ProcKind | None = None
        self._shutting_down = False
        # The manager's thread has an exchange in flight, or is taking in its outcome; started
        # only while not _shutting_down, both under _lock (ruling 130(d), ``release``).
        self._exchanging = False
        self._index: int | None = None  # the master this manager holds
        self._pending_close: int | None = None  # its own master, still to be closed
        self._stale: set[int] = set()
        self._confirmed = False  # a matching confirmation is in force
        self._connect_pressed = False
        self._exchanges: deque[dict[str, Any]] = deque(maxlen=_EXCHANGE_RING)
        self._failure_counts: Counter[str] = Counter()
        self._confirmation: dict[str, Any] | None = None

        # The manager's thread only.
        self._proc: _Procedure | None = None
        self._step: _Step | None = None
        self._advancing = False
        self._cut_after_step = False  # a latch: the procedure ends after its read-back
        self._latch_number: int | None = None  # the latch number last seen; None before a cycle
        self._stream_number: int | None = None  # the stream number last seen; None before a cycle
        self._bound_connection: int | None = None
        self._connect_started_ns = 0
        self._failures = 0  # consecutive rejected exchanges
        self._init_direction: int | None = None
        self._poll_due_ns = 0
        self._last_write_ns: int | None = None
        self._last_position_write_ns: int | None = None
        self._home: _HomeTiming | None = None
        self._allowed_ns = 0  # time during which exchanges were allowed
        self._prev_cycle_ns: int | None = None
        self._prev_allowed = False

    # -- called by the core (under its state lock): never wait ---------------------------------

    def view(self) -> EndEffectorView:
        """The present view; a reference read."""
        return self._view

    def connect(self) -> str | None:
        """Connect gripper. None: accepted (nothing is sent when ``comms`` is ok); else busy."""
        with self._lock:
            view = self._view
            if self._shutting_down or view.connecting or view.homing:
                return "busy"
            if view.comms == "ok":
                return None
            self._connect_requested_ns = self._clock_ns()
            self._connect_pressed = True
            self._view = replace(view, connecting=True)
            self._view_dirty = True
        self._wake.set()
        return None

    def home(self) -> str | None:
        """Home the gripper. None: accepted; else ``end_effector_down`` or ``busy``."""
        with self._lock:
            refusal = self._refusal_locked()
            if refusal is not None:
                return refusal
            if self._writes_waiting_locked():
                return "busy"
            self._home_requested = True
            self._confirmed = False  # homed stays false until this home passes its check
            self._view = replace(self._view, homing=True, homed=False)
            self._view_dirty = True
        self._wake.set()
        return None

    def move(self, opening_permille: int, force_percent: int | None) -> str | None:
        """Move the jaws (0 closed, 1000 open). None: accepted; else ``end_effector_down``,
        ``busy`` or ``not_homed``. ``ValueError`` for a value outside its range."""
        dh_ag145.check_write(dh_ag145.REG_POSITION, opening_permille)
        if force_percent is not None:
            dh_ag145.check_write(dh_ag145.REG_FORCE, force_percent)
        with self._lock:
            refusal = self._refusal_locked()
            if refusal is not None:
                return refusal
            if self._view.homed is not True:
                return "not_homed"
            self._move_slot = (opening_permille, force_percent)  # latest wins
        self._wake.set()
        return None

    def set_force(self, force_percent: int) -> str | None:
        """Write the force for the next move. None: accepted; else ``end_effector_down`` or
        ``busy``. ``ValueError`` for a value outside 20 to 100."""
        dh_ag145.check_write(dh_ag145.REG_FORCE, force_percent)
        with self._lock:
            refusal = self._refusal_locked()
            if refusal is not None:
                return refusal
            self._force_request = force_percent
        self._wake.set()
        return None

    def _refusal_locked(self) -> str | None:
        view = self._view
        if view.comms != "ok":
            return "end_effector_down"
        if self._shutting_down or view.connecting or view.homing:
            return "busy"
        return None

    def _writes_waiting_locked(self) -> bool:
        return (
            self._move_slot is not None
            or self._force_request is not None
            or self._active in ("move", "force")
        )

    # -- the thread ----------------------------------------------------------------------------

    def run(self, stopping: threading.Event) -> None:
        """The body of ``cr3-ee-<id>``: ``cycle``, then sleep to the time it returned."""
        while not stopping.is_set():
            try:
                due_ns = self.cycle()
            except Exception:  # noqa: BLE001 - logged; the thread must keep its rules running
                _log.exception("end-effector cycle of robot %s failed", self._robot_id)
                due_ns = self._clock_ns() + round(_ERROR_BACKOFF_S * _NS)
            self._sleep_until(due_ns, stopping)

    def _sleep_until(self, due_ns: int, stopping: threading.Event) -> None:
        """Sleep to ``due_ns`` in steps of at most ``EE_WAKE_SLICE_S``; wake for the mailbox."""
        while not stopping.is_set():
            if self._wake.is_set():
                self._wake.clear()
                return
            remaining_ns = due_ns - self._clock_ns()
            if remaining_ns <= 0:
                return
            self._sleep(min(remaining_ns / _NS, EE_WAKE_SLICE_S))

    def cycle(self) -> int:
        """Do the work that is due now (at most one exchange); return the ``perf_counter_ns``
        at which the manager wants to run again."""
        now = self._clock_ns()
        facts = self._facts()
        allowed = facts.link_up and facts.may_exchange
        if self._prev_cycle_ns is not None and self._prev_allowed:
            self._allowed_ns += now - self._prev_cycle_ns
        self._prev_cycle_ns = now
        self._prev_allowed = allowed
        try:
            self._flush()
            self._take_connect(facts)
            self._watch(facts, now)
            due_ns = self._work(facts, now)
        finally:
            # The exchange of this cycle, if any, and what its outcome changed (a created
            # master's index) are done: ``release`` may now decide (ruling 130(d)).
            with self._lock:
                self._exchanging = False
        self._flush()
        return due_ns

    # -- what each cycle checks ----------------------------------------------------------------

    def _take_connect(self, facts: EndEffectorFacts) -> None:
        with self._lock:
            requested_ns = self._connect_requested_ns
            self._connect_requested_ns = None
            if requested_ns is None:
                return
            if self._pending_close is not None:  # step 1 closes it
                self._stale.add(self._pending_close)
                self._pending_close = None
        self._connect_started_ns = requested_ns
        self._bound_connection = facts.dashboard_connection
        self._event("connecting", "Connecting to the gripper.")
        if not facts.link_up:
            self._lose("link_lost")
            return
        self._start("connect", self._connect_procedure())

    def _watch(self, facts: EndEffectorFacts, now: int) -> None:
        connected = self._view.comms == "ok" or self._active == "connect"
        bound = facts.link_up and facts.dashboard_connection == self._bound_connection
        if connected:
            if not bound:
                self._lose("link_lost")
            elif not facts.powered:
                self._lose("powered_off")
        if not bound:
            with self._lock:
                if self._pending_close is not None:  # never sent on another connection
                    self._stale.add(self._pending_close)
                    self._pending_close = None
        latch_number = self._latch_number
        self._latch_number = facts.stop_latch_number
        stream_number = self._stream_number
        self._stream_number = facts.stream_number
        if facts.stop_latched or (
            latch_number is not None and latch_number != facts.stop_latch_number
        ):
            self._latched()
        elif facts.shutting_down or (
            stream_number is not None and stream_number != facts.stream_number
        ):
            # Rulings 130(c) and 134: a stream admitted (even one already ended) or the shutdown
            # begun discards the moves and forces not yet written and ends a home whose first
            # write has not gone out, exactly as a latch does.
            self._latched()
        if self._active == "connect" and now - self._connect_started_ns >= round(
            CONNECT_TIMEOUT_S * _NS
        ):
            self._fail("connect_timeout")
        home = self._home
        if self._active == "home" and home is not None:
            # Both limits on the clock that stands still while exchanges may not start
            # (gripper.md 7; ruling 130(e), R4A-N5).
            waited_ns = self._allowed_ns - home.allowed_at_write_ns
            if not home.seen_start and waited_ns > round(HOME_START_TIMEOUT_S * _NS):
                self._end_home("not_started")
            elif waited_ns > round(HOME_TIMEOUT_S * _NS):
                self._end_home("timeout")

    def _latched(self) -> None:
        """At the Stop latch, an admitted stream and the shutdown's first act (rulings 130(c)
        and 134): what has not been written is discarded (``_discard_writes``), and a home whose
        write has not gone out ends ``not_started``; no write starts. A write that has gone out
        is still followed by its read-back, and by nothing after it (ruling 123(b))."""
        with self._lock:
            home_waiting = self._home_requested
            self._home_requested = False
        if not self._discard_writes() and (
            home_waiting or (self._active == "home" and self._home is None)
        ):
            # The write of register 256 has not gone out; it never will after this latch.
            self._end_home("not_started")

    def _discard_writes(self) -> bool:
        """The waiting move and force are discarded, and a move or force in progress is cut
        before its next write; a write that has gone out is still followed by its read-back
        (ruling 123(b)). Nothing is published. True when a move or force procedure was in
        progress."""
        with self._lock:
            self._move_slot = None
            self._force_request = None
        if self._active not in ("move", "force"):
            return False
        step = self._step
        if isinstance(step, _Request) and not step.write:  # the read-back of a sent write
            self._cut_after_step = True
        else:
            self._cancel_proc()
        return True

    # -- the work ------------------------------------------------------------------------------

    def _work(self, facts: EndEffectorFacts, now: int) -> int:
        with self._lock:
            shutting_down = self._shutting_down
            pending_close = self._pending_close
        if shutting_down:
            return now + round(_IDLE_WAKE_S * _NS)
        if self._proc is None:
            self._start_next(now)
        if pending_close is None and self._proc is None:
            return self._idle_due(now)
        if not (facts.link_up and facts.may_exchange):
            return now + round(EE_WAKE_SLICE_S * _NS)
        if pending_close is not None:
            if not self._close_own(pending_close):  # unsent: tried again after a wake slice
                return self._clock_ns() + round(EE_WAKE_SLICE_S * _NS)
            return self._clock_ns()
        step = self._step
        if isinstance(step, _Wait):
            if now < step.until_ns:
                return step.until_ns
            self._advance(None)
            step = self._step
        if not isinstance(step, _Request):
            return self._clock_ns()
        if step.write and facts.stop_latched:
            self._latched()
            return self._clock_ns()
        proc = self._proc
        start_ns = self._clock_ns()
        outcome = self._exchange(step)
        if outcome.kind == "unsent":  # not a failure: tried again when it may
            return self._clock_ns() + round(EE_WAKE_SLICE_S * _NS)
        if step.write:
            self._last_write_ns = start_ns
            if step.address == dh_ag145.REG_POSITION:
                self._last_position_write_ns = start_ns
        result = self._classify(step, outcome)
        self._after(step, result)
        if self._proc is proc:
            self._advance(result)
            if self._cut_after_step and self._proc is proc:  # the read-back is made: no more
                self._cancel_proc()
        return self._clock_ns()

    def _idle_due(self, now: int) -> int:
        if self._view.comms != "ok":
            return now + round(_IDLE_WAKE_S * _NS)
        due = min(self._poll_due_ns, now + round(POLL_ACTIVE_S * _NS))
        with self._lock:
            waiting = self._move_slot is not None
        if waiting and self._last_position_write_ns is not None:
            due = min(due, self._last_position_write_ns + round(MOVE_MIN_INTERVAL_S * _NS))
        return due

    def _start_next(self, now: int) -> None:
        if self._view.comms != "ok":
            return
        with self._lock:
            force = self._force_request
            home = self._home_requested
            slot = self._move_slot
            spaced = self._last_position_write_ns is None or now - self._last_position_write_ns >= (
                round(MOVE_MIN_INTERVAL_S * _NS)
            )
            if force is not None:
                self._force_request = None
            elif home:
                self._home_requested = False
            elif slot is not None and spaced:
                self._move_slot = None
        if force is not None:
            self._start("force", self._force_procedure(force))
        elif home:
            self._start("home", self._home_procedure())
        elif slot is not None and spaced:
            self._start("move", self._move_procedure(*slot))
        elif now >= self._poll_due_ns:
            self._start("poll", self._poll_procedure())

    def _close_own(self, index: int) -> bool:
        """The ``ModbusClose`` of this manager's own master (after a failure or a power-off);
        False when it came back unsent (it stays pending)."""
        outcome = self._exchange(
            _Request(self._driver.close_master(index), write=False, origin="server")
        )
        if outcome.kind == "unsent":
            return False
        with self._lock:
            self._pending_close = None
            if outcome.kind != "ok":
                self._stale.add(index)
        return True

    def _exchange(self, request: _Request) -> ExchangeOutcome:
        """One exchange of the manager's thread. Not started once ``release`` has begun: the
        check and the mark of an exchange in flight are one section of the manager's lock, the
        same that ``release`` sets ``_shutting_down`` in (ruling 130(d))."""
        with self._lock:
            if self._shutting_down:
                return _NOT_STARTED
            self._exchanging = True
        return self._link_exchange(request)

    def _link_exchange(self, request: _Request) -> ExchangeOutcome:
        start_ns = self._clock_ns()
        outcome = self._link.exchange(request.command, write=request.write, origin=request.origin)
        duration_ms = (self._clock_ns() - start_ns) / 1_000_000.0
        with self._lock:
            self._exchanges.append(
                {
                    "command": request.command,
                    "origin": request.origin,
                    "outcome": outcome.kind,
                    "error_id": outcome.error_id,
                    "duration_ms": duration_ms,
                }
            )
        return outcome

    def _classify(self, request: _Request, outcome: ExchangeOutcome) -> _Result:
        if outcome.kind == "rejected":
            return _Result("rejected")
        if outcome.kind == "closed":  # the connection was lost under it (ruling 130(g))
            return _Result("lost")
        if outcome.kind != "ok":  # timeout
            return _Result("timeout")
        if request.create:
            index = self._driver.master_index(outcome.body)
            return _Result("rejected") if index is None else _Result("ok", (index,))
        if request.count and request.address is not None:
            values = self._driver.register_values(outcome.body, request.address, request.count)
            return _Result("rejected") if values is None else _Result("ok", values)
        return _Result("ok")

    def _after(self, request: _Request, result: _Result) -> None:
        """The rules every exchange's outcome follows (gripper.md 4)."""
        if result.kind == "timeout":
            self._fail("timeout")
            return
        if result.kind == "lost":
            # Ruling 130(g): a lost link, in every procedure, as gripper.md 3 says; never
            # ``failed`` and never counted towards FAILURES_TO_DOWN.
            self._lose("link_lost")
            return
        if self._active != "connect":  # the open procedure ends at a rejection by its table
            if result.kind == "rejected":
                self._failures += 1
                if self._failures >= FAILURES_TO_DOWN:
                    self._fail("rejected")
                    return
            else:
                self._failures = 0
        if (
            result.kind == "ok"
            and request.address == dh_ag145.REG_INIT_STATE
            and request.count == 3
        ):
            self._apply_status(result.values)

    def _apply_status(self, values: tuple[int, ...]) -> None:
        status = dh_ag145.decode_status(values, open_at_1000=self._open_at_1000)
        previous = self._view.grasp
        changes: dict[str, Any] = {
            "grasp": status.grasp,
            "opening_permille": status.opening_permille,
            "t_poll_ns": self._clock_ns(),
        }
        if self._view.comms == "ok":
            changes["homed"] = status.initialised and self._confirmed
        self._update(**changes)
        # No grasp event from the read of the open procedure (the first read after Connect).
        if self._active != "connect" and previous is not None and previous != status.grasp:
            if status.grasp == "holding":
                self._event("object_caught", "The gripper caught an object.")
            elif status.grasp == "dropped":  # whatever was read before (ruling 123(d))
                self._event("object_dropped", "The gripper dropped an object.", level="warning")

    # -- procedures ----------------------------------------------------------------------------

    def _start(self, kind: _ProcKind, proc: _Procedure) -> None:
        self._proc = proc
        self._step = None
        with self._lock:
            self._active = kind
        self._advance(None)

    def _advance(self, value: _Result | None) -> None:
        proc = self._proc
        if proc is None:
            return
        self._advancing = True
        try:
            step: _Step | None = proc.send(value)
        except StopIteration:
            step = None
        except BaseException:
            self._clear_proc()
            raise
        finally:
            self._advancing = False
        if self._proc is not proc:  # it ended itself through a failure
            if step is not None:
                proc.close()
            return
        if step is None:
            self._clear_proc()
        else:
            self._step = step

    def _clear_proc(self) -> None:
        self._proc = None
        self._step = None
        self._cut_after_step = False
        with self._lock:
            self._active = None

    def _cancel_proc(self) -> None:
        proc = self._proc
        self._clear_proc()
        if proc is not None and not self._advancing:
            proc.close()

    def _read(self, address: int, count: int, origin: ExchangeOrigin) -> _Request:
        index = self._index
        assert index is not None
        return _Request(
            self._driver.read_registers(index, address, count),
            write=False,
            origin=origin,
            address=address,
            count=count,
        )

    def _write(self, address: int, value: int) -> _Request:
        index = self._index
        assert index is not None
        return _Request(
            self._driver.write_register(index, address, value),
            write=True,
            origin="operator",
            address=address,
        )

    def _connect_procedure(self) -> _Procedure:
        """The open procedure of gripper.md 3, one exchange per step."""
        for index in sorted(self._stale):  # step 1; outcomes ignored
            yield _Request(self._driver.close_master(index), write=False, origin="operator")
            with self._lock:
                self._stale.discard(index)
        create = _Request(
            self._driver.create_master(self._config.slave_id),
            write=False,
            origin="operator",
            create=True,
        )
        cleaned = False
        while True:  # step 2
            result = yield create
            if result is not None and result.kind == "ok":
                break
            if cleaned:
                self._fail("no_master")
                return
            cleaned = True
            for index in _MASTER_INDICES:  # step 3, once per procedure
                yield _Request(self._driver.close_master(index), write=False, origin="operator")
                with self._lock:
                    self._stale.discard(index)
        with self._lock:
            self._index = result.values[0]
        status = yield self._read(dh_ag145.REG_INIT_STATE, 3, "operator")  # step 4
        if status is None or status.kind != "ok":
            self._fail("no_answer")
            return
        read: list[int] = []
        for address in (dh_ag145.REG_FORCE, dh_ag145.REG_POSITION, dh_ag145.REG_INIT_DIRECTION):
            value = yield self._read(address, 1, "operator")  # step 5
            if value is None or value.kind != "ok":
                self._fail("no_answer")
                return
            read.append(value.values[0])
        force, position, direction = read
        self._init_direction = direction
        self._confirmed = self._load_confirmation()
        self._failures = 0
        initialised = status.values[0] == 1
        self._update(
            comms="ok",
            reason=None,
            connecting=False,
            force_percent=force,
            target_permille=self._target(position),
            homed=initialised and self._confirmed,
        )
        self._event("comms_restored", "The gripper is connected.")
        self._poll_due_ns = self._clock_ns() + self._poll_period_ns()

    def _target(self, register: int) -> int | None:
        """The reference position as an opening; a value outside 0 to 1000 (the register's
        power-up value is not known) is reported as no value (ruling 130(e), R4A-N8)."""
        if 0 <= register <= 1000:
            return dh_ag145.register_to_opening(register, open_at_1000=self._open_at_1000)
        return None

    def _poll_procedure(self) -> _Procedure:
        yield self._read(dh_ag145.REG_INIT_STATE, 3, "poll")
        self._poll_due_ns = self._clock_ns() + self._poll_period_ns()  # from the end of the poll

    def _poll_period_ns(self) -> int:
        view = self._view
        recent_write = (
            self._last_write_ns is not None
            and self._clock_ns() - self._last_write_ns < round(_ACTIVE_AFTER_WRITE_S * _NS)
        )
        active = view.homing or view.grasp == "moving" or recent_write
        return round((POLL_ACTIVE_S if active else POLL_IDLE_S) * _NS)

    def _verified_write(self, address: int, value: int) -> Generator[_Step, _Result | None, bool]:
        """Write one register, then read it back as the next exchange (gripper.md 6). A rejected
        write publishes the ``warning`` notice ``end_effector_write_rejected`` naming what was
        refused (ruling 130(e), R4A-N4); the third rejection in a row fails ``comms`` instead
        (``_after``) and the procedure does not come back here."""
        result = yield self._write(address, value)
        if result is not None and result.kind == "rejected":
            # Ruling 136(f): an error answer does not prove the gripper did not act.
            if address == dh_ag145.REG_FORCE:
                what = f"the force setting of {value} percent"
            else:
                opening = dh_ag145.register_to_opening(value, open_at_1000=self._open_at_1000)
                what = f"the move to {opening} per mille"
            self._events.publish(
                kind="notice",
                level="warning",
                robot_id=self._robot_id,
                message=f"The gripper refused {what}. Look at the jaws before you press again.",
                data={"code": _WRITE_REJECTED_CODE},
            )
        if result is None or result.kind != "ok":
            return False
        back = yield self._read(address, 1, "operator")
        if back is None or back.kind != "ok":
            return False
        read = back.values[0]
        if read != value:
            self._fail("write_not_verified", addr=address, v=value, r=read)
            return False
        if address == dh_ag145.REG_FORCE:
            self._update(force_percent=read)
        else:
            opening = dh_ag145.register_to_opening(read, open_at_1000=self._open_at_1000)
            self._update(target_permille=opening)
        return True

    def _force_procedure(self, force_percent: int) -> _Procedure:
        yield from self._verified_write(dh_ag145.REG_FORCE, force_percent)

    def _move_procedure(self, opening_permille: int, force_percent: int | None) -> _Procedure:
        """gripper.md 8: the force first when it differs from the last one read."""
        force_differs = force_percent is not None and force_percent != self._view.force_percent
        if force_differs and not (
            yield from self._verified_write(dh_ag145.REG_FORCE, force_percent)
        ):
            return
        register = dh_ag145.opening_to_register(opening_permille, open_at_1000=self._open_at_1000)
        if (yield from self._verified_write(dh_ag145.REG_POSITION, register)):
            self._event("moved", "The gripper took the move command.")

    def _home_procedure(self) -> _Procedure:
        """gripper.md 7, steps 1 to 5; the time limits are watched by ``_watch``."""
        self._confirmed = False
        self._update(homing=True, homed=False)
        direction = self._init_direction
        if direction != 0:
            self._end_home("direction_not_open", d=direction)
            return
        written = yield self._write(dh_ag145.REG_INITIALISE, 1)
        if written is None or written.kind != "ok":
            self._end_home("rejected")
            return
        timing = _HomeTiming(
            write_ns=self._last_write_ns or self._clock_ns(), allowed_at_write_ns=self._allowed_ns
        )
        self._home = timing
        self._event("homing", "The gripper is homing.")
        first = yield self._read(dh_ag145.REG_INITIALISE, 1, "operator")
        timing.seen_start = timing.seen_start or _reads(first, 1)
        while True:
            yield _Wait(self._clock_ns() + round(POLL_ACTIVE_S * _NS))
            initialise = yield self._read(dh_ag145.REG_INITIALISE, 1, "poll")
            timing.seen_start = timing.seen_start or _reads(initialise, 1)
            status = yield self._read(dh_ag145.REG_INIT_STATE, 3, "poll")
            if (
                timing.seen_start
                and _reads(initialise, 0)
                and status is not None
                and status.kind == "ok"
                and status.values[0] == 1
            ):
                break
        position = status.values[2]
        self._home = None
        finding = dh_ag145.direction_finding(position, end_band=END_BAND_PERMILLE)
        if finding == "no_end":
            self._end_home("no_end", r=position)
            return
        if finding != ("open_at_1000" if self._open_at_1000 else "open_at_0"):
            self._remove_confirmation()
            self._end_home("direction_mismatch", r=position)
            return
        self._store_confirmation(position)
        self._confirmed = True
        self._update(homing=False, homed=True)
        self._event("homed", "The gripper is homed.")

    def _end_home(self, reason: str, **values: int) -> None:
        """A home ends as ``home_failed``; ``homed`` stays false."""
        self._home = None
        with self._lock:
            self._home_requested = False
        if self._active == "home":
            self._cancel_proc()
        self._update(homing=False, homed=False if self._view.comms == "ok" else self._view.homed)
        message = _HOME_MESSAGES[reason].format(n=f"{HOME_TIMEOUT_S:g}", **values)
        self._event("home_failed", message, reason=reason, level="warning")

    # -- failures and losses -------------------------------------------------------------------

    def _fail(self, reason: str, **values: int) -> None:
        """``comms`` failed: nothing is tried again until ``connect`` (gripper.md 4)."""
        with self._lock:
            index = self._index
            self._index = None
            if index is not None:
                self._stale.add(index)
                if reason != "timeout":  # after a timeout the link is gone
                    self._pending_close = index
            homing = self._view.homing
            self._discard_requests_locked()
            self._failure_counts[reason] += 1
        self._failures = 0
        self._home = None
        self._cancel_proc()
        self._update(comms="failed", reason=reason, connecting=False, homing=False)
        message = _COMMS_MESSAGES[reason].format(n=f"{CONNECT_TIMEOUT_S:g}", **values)
        self._event("comms_failed", message, reason=reason, level="warning")
        if homing:
            self._event("home_failed", _HOME_MESSAGES["comms"], reason="comms", level="warning")

    def _lose(self, reason: Literal["link_lost", "powered_off"]) -> None:
        """``comms`` not_connected again: a lost link or a power-off (gripper.md 3)."""
        with self._lock:
            index = self._index
            self._index = None
            if reason == "link_lost":
                if index is not None:
                    self._stale.add(index)
                if self._pending_close is not None:
                    self._stale.add(self._pending_close)
                    self._pending_close = None
            elif index is not None:
                self._pending_close = index  # released: the server's own master
            homing = self._view.homing
            self._discard_requests_locked()
            self._failure_counts[reason] += 1
        self._failures = 0
        self._home = None
        self._cancel_proc()
        self._update(comms="not_connected", reason=reason, connecting=False, homing=False)
        self._event("disconnected", _COMMS_MESSAGES[reason], reason=reason, level="warning")
        if homing:
            self._event("home_failed", _HOME_MESSAGES["comms"], reason="comms", level="warning")

    def _discard_requests_locked(self) -> None:
        self._home_requested = False
        self._move_slot = None
        self._force_request = None

    # -- the stored direction confirmation (gripper.md 5) --------------------------------------

    def _binding(self) -> dict[str, Any]:
        """The five fields a confirmation must match."""
        return {
            "robot_id": self._robot_id,
            "host": self._host,
            "driver": self._config.driver,
            "slave_id": self._config.slave_id,
            "open_at_1000": self._open_at_1000,
        }

    def _load_confirmation(self) -> bool:
        """True for a readable file of this format whose five bound fields all match."""
        try:
            document, _ = read_versioned(
                self._path,
                kind=_STORAGE_KIND,
                current_version=_FORMAT_VERSION,
                data_dir=self._data_dir,
                fail_closed=True,
            )
        except StorageError as exc:  # unreadable or newer: no confirmation
            _log.warning("the gripper's direction confirmation does not count: %s", exc)
            document = None
        with self._lock:
            self._confirmation = document
        if document is None or document.get("format_version") != _FORMAT_VERSION:
            return False
        return all(
            type(document.get(key)) is type(value) and document.get(key) == value
            for key, value in self._binding().items()
        )

    def _store_confirmation(self, register_after_home: int) -> None:
        document: dict[str, Any] = {
            "format_version": _FORMAT_VERSION,
            **self._binding(),
            "register_after_home": register_after_home,
            "confirmed_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "server_version": __version__,
        }
        text = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
        try:
            aside = self._set_aside_if_in_the_way()
            write_atomic(self._path, text.encode("utf-8"))
        except StorageError as exc:  # homed for this run only (ruling 123(e))
            _log.error("the gripper's direction confirmation could not be stored: %s", exc)
            self._events.publish(
                kind="notice",
                level="warning",
                robot_id=self._robot_id,
                message=(
                    "The gripper is homed, but its direction confirmation could not be stored "
                    f"({exc}). Home will be needed again after a restart of the server."
                ),
                data={"code": _NOT_STORED_CODE},
            )
            return
        if aside is not None:
            name, why = aside
            self._events.publish(
                kind="notice",
                level="warning",
                robot_id=self._robot_id,
                message=(
                    f"The gripper's direction confirmation {self._path.name} {why}; it was kept "
                    f"as {name} and a new confirmation was written to {self._path.name}."
                ),
                data={"code": _SET_ASIDE_CODE},
            )
        with self._lock:
            self._confirmation = document

    def _set_aside_if_in_the_way(self) -> tuple[str, str] | None:
        """A file written by a newer version, or one that cannot be read, is renamed beside
        itself (``<name>.newer-<UTC>`` or ``<name>.corrupt-<UTC>``) before a new confirmation is
        written; returns the new name and why, for the notice. A readable file of this format
        is simply replaced. ``StorageError`` if the rename fails: nothing is then written.
        """
        try:
            raw = self._path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError:
            raw = None
        kind = "corrupt"
        if raw is not None:
            try:
                document = json.loads(raw.decode("utf-8"))
            except UnicodeDecodeError, ValueError:
                document = None
            version = document.get("format_version") if isinstance(document, dict) else None
            if isinstance(version, int) and not isinstance(version, bool):
                if version <= _FORMAT_VERSION:
                    return None
                kind = "newer"
        stamp = datetime.now(UTC).strftime(_STAMP_FORMAT)
        aside = self._path.with_name(f"{self._path.name}.{kind}-{stamp}")
        try:
            self._path.replace(aside)
        except OSError as exc:
            raise StorageError(f"could not set aside {self._path.name}: {exc}", self._path) from exc
        why = (
            "was written by a newer version of this software"
            if kind == "newer"
            else "could not be read"
        )
        return aside.name, why

    def _remove_confirmation(self) -> None:
        try:
            self._path.unlink(missing_ok=True)
        except OSError as exc:
            _log.error("the gripper's direction confirmation could not be removed: %s", exc)
        with self._lock:
            self._confirmation = None

    # -- view and events -----------------------------------------------------------------------

    def _update(self, **changes: Any) -> None:
        """Replace the view and publish it (the manager's thread; never under its lock)."""
        with self._lock:
            self._view = replace(self._view, **changes)
            self._view_dirty = False
            view = self._view
        self._publish(view)

    def _flush(self) -> None:
        with self._lock:
            dirty = self._view_dirty
            self._view_dirty = False
            view = self._view
        if dirty:
            self._publish(view)

    def _event(
        self, what: str, message: str, *, reason: str | None = None, level: EventLevel = "info"
    ) -> None:
        view = self._view
        age_ms = (
            None
            if view.t_poll_ns is None
            else max((self._clock_ns() - view.t_poll_ns) / 1_000_000.0, 0.0)
        )
        state = {
            "comms": view.comms,
            "homed": view.homed,
            "grasp": view.grasp,
            "opening_permille": view.opening_permille,
            "target_permille": view.target_permille,
            "force_percent": view.force_percent,
            "age_ms": age_ms,
            "reason": view.reason,
            "homing": view.homing,
            "connecting": view.connecting,
        }
        self._events.publish(
            kind="end_effector",
            message=message,
            robot_id=self._robot_id,
            level=level,
            data={"what": what, "state": state, "reason": reason},
        )

    # -- shutdown and diagnostics --------------------------------------------------------------

    def release(self, timeout_s: float) -> bool:
        """Shutdown step 5: one ``ModbusClose`` of the master held; returns within
        ``timeout_s``. True when no master is held afterwards. Writes no register.

        Ruling 130(d): from the section of the manager's lock that sets ``_shutting_down`` the
        manager's thread starts no exchange (``_exchange`` checks the flag and marks an exchange
        in flight in one section of that lock). An exchange it already has in flight is waited
        for, with what its outcome changes (the index a ``ModbusCreate`` returned), within
        ``timeout_s``; only then is the index to close read. So the close is the only exchange
        of this manager from then on: none can go out beside it or after it. False, with nothing
        sent, when that exchange has not ended within ``timeout_s``."""
        deadline_ns = time.perf_counter_ns() + round(timeout_s * _NS)
        with self._lock:
            self._shutting_down = True  # the manager's thread starts no exchange after this
        while True:
            with self._lock:
                if not self._exchanging:
                    index = self._index if self._index is not None else self._pending_close
                    break
            remaining_ns = deadline_ns - time.perf_counter_ns()
            if remaining_ns <= 0:
                return False
            time.sleep(min(remaining_ns / _NS, EE_WAKE_SLICE_S))
        if index is None:
            return True
        command = self._driver.close_master(index)
        done: list[ExchangeOutcome] = []

        def close() -> None:
            done.append(self._link_exchange(_Request(command, write=False, origin="server")))

        closer = threading.Thread(target=close, name=f"cr3-eerel-{self._robot_id}", daemon=True)
        closer.start()
        while closer.is_alive():
            remaining_ns = deadline_ns - time.perf_counter_ns()
            if remaining_ns <= 0:
                break
            time.sleep(min(remaining_ns / _NS, EE_WAKE_SLICE_S))
        if not done or done[0].kind != "ok":
            return False
        with self._lock:
            if self._index == index:
                self._index = None
            if self._pending_close == index:
                self._pending_close = None
        return True

    def diagnostics(self) -> Mapping[str, Any]:
        """Plain values for ``robots/<id>/end_effector.json`` (M6 section 8.3)."""
        with self._lock:
            return {
                "view": asdict(self._view),
                "master_index": self._index,
                "pending_close": self._pending_close,
                "stale_indices": sorted(self._stale),
                "consecutive_failures": self._failures,
                "failures": dict(self._failure_counts),
                "connect_pressed": self._connect_pressed,
                "init_direction": self._init_direction,
                "confirmed": self._confirmed,
                "confirmation": None if self._confirmation is None else dict(self._confirmation),
                "exchanges": [dict(item) for item in self._exchanges],
            }


def _reads(result: _Result | None, value: int) -> bool:
    """True when a one-register read succeeded with ``value``."""
    return result is not None and result.kind == "ok" and result.values == (value,)
