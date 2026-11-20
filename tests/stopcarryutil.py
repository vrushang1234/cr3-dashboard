"""How the Stop sequence's commands are carried over one or two dashboard connections (T6.20,
BOARD.md ruling 127), judged from the fake robot's own record of what arrived, on which
connection and when.

Written from the specification only: `core.md` 4.4 ("Carrying `STOP` jobs", "Nothing is written
once the core has been told to stop") and 7.3 (G2, G4, the outstanding `DisableRobot()`),
`motion.md` 12 (the lateness table, the invariant, the fence), `session.md` 10.1, `fake-robot.md`
6 and M6 section 19. Everything here uses public interfaces only: `RobotCore.submit`,
`snapshot`, the event bus, and the fake robot's `received()`, `snapshot()`, faults and setters.

**Which connection.** The fake robot numbers dashboard connections in order of acceptance; it
does not know which of the core's two connections a number belongs to. The core's two
connections differ in what they carry: the main connection is brought up with one `RobotMode()`
and then polls `GetErrorID()`; the reserved Stop connection is brought up with `RobotMode()` and
polls `RobotMode()`. So a connection that carried `GetErrorID()` and no second `RobotMode()` is
the main one, and every other connection of a robot with the reserved connection configured is a
reserved one. A reserved connection that wrongly carried a `GetErrorID()` still polls
`RobotMode()`, so it is still recognised (criterion 17).
"""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from backend.core.drivers import Command, CommandResult
from backend.core.events import Event
from backend.core.state_machine import CommandKind
from backend.sim import FakeRobot
from backend.sim.records import ReceivedCommand
from tests.conftest import CoreFactory
from tests.dragutil import Attendance, DragRig
from tests.motionrig import MotionRig, build
from tests.support import wait_until

# motion.md 12 and M6 section 19.4 (the specified values, not the product's constants).
T_REPLY_S = 2.0  # the reply timeout of ResetRobot(), StopDrag() and DisableRobot()
R_S = 0.2  # the first reconnect delay of either connection
ORDER_WAIT_S = 0.1  # STOP_ORDER_WAIT_S
STOP_PLANNED_TIMEOUT_S = 1.5
STOP_RESET_TIMEOUT_S = 1.0
STOP_DISABLE_TIMEOUT_S = 1.5
OPERATOR_RESET_DUE_S = STOP_PLANNED_TIMEOUT_S  # 1.5
OPERATOR_DISABLE_DUE_S = STOP_PLANNED_TIMEOUT_S + STOP_RESET_TIMEOUT_S  # 2.5
FAULT_DISABLE_DUE_S = STOP_RESET_TIMEOUT_S  # 1.0
FAULT_ESTOP_DUE_S = STOP_RESET_TIMEOUT_S + STOP_DISABLE_TIMEOUT_S  # 2.5
# M6 19.7: "± 0.1" is the suites' rung tolerance; a ResetRobot() may arrive up to 0.03 s later
# than stated (the fence); the one-connection times carry ± 0.15; counts are over 6.5 s.
RUNG_TOL_S = 0.1
ONE_TOL_S = 0.15
FENCE_ALLOW_S = 0.03
WINDOW_S = 6.5
# motion.md 12 allowed the comparison of two runs 0.1 s; ruling 137(d) tightens it to what the
# measurements show once a reserved worker asleep in an order wait no longer counts as free: over
# 3 runs of criterion 12's 8 pairs (T6.28-tests) the worst was +0.0114 s (DisableRobot(), the
# time for one worker to wake the other), so 0.025 s leaves a margin of 0.0136 s. A ResetRobot()
# written after a jog also carries its fence (one tick period, FENCE_ALLOW_S): its phase in the
# tick differs between the two runs (measured up to +0.0305 s).
INVARIANT_ALLOW_S = 0.025
TICK_S = 0.030  # the fence: a ResetRobot() no earlier than one tick period after the last ServoJ
# Arrivals of two connections are stamped by two threads of the fake robot (tests/faults/
# test_motion_fence.py, ARRIVAL_TOL_S): a ready thread can wait one switch interval (5 ms).
ARRIVAL_TOL_S = 0.005

STOP_CLASS = frozenset({"stopdrag", "resetrobot", "disablerobot"})
RESERVED_ALLOWED = STOP_CLASS | {"robotmode"}
MODBUS = frozenset({"modbuscreate", "modbusclose", "getholdregs", "setholdregs"})
DRIFT = (3.0, 0.0, 0.0, 0.0, 0.0, 0.0)  # an arm moved by something other than a stream of ours
STILL = (0.0,) * 6
RESERVED = {"reserve_stop_connection": True}

Kind = Literal["main", "reserved"]


# -- which connection ---------------------------------------------------------------------------


def connection_kinds(received: Iterable[ReceivedCommand], two: bool) -> dict[int, Kind]:
    """Each dashboard connection number: `main` or `reserved` (see the module's docstring)."""
    by_conn: dict[int, list[str]] = defaultdict(list)
    for r in received:
        if r.port == "dashboard":
            by_conn[r.connection_id].append(r.name)
    kinds: dict[int, Kind] = {}
    for conn, names in by_conn.items():
        main = not two or ("geterrorid" in names and names.count("robotmode") <= 1)
        kinds[conn] = "main" if main else "reserved"
    return kinds


def reserved_violations(received: Sequence[ReceivedCommand], two: bool) -> list[str]:
    """Criterion 17: what a reserved connection carried besides `RobotMode()` and the three
    Stop commands (`StopDrag()` only with `drag` granted: every rig here has it)."""
    if not two:
        return []
    kinds = connection_kinds(received, two)
    return [
        f"{r.name} on reserved connection {r.connection_id}"
        for r in received
        if r.port == "dashboard"
        and kinds.get(r.connection_id) == "reserved"
        and (r.name not in RESERVED_ALLOWED or r.name in MODBUS)
    ]


# -- one run of a scenario -----------------------------------------------------------------------


@dataclass(frozen=True)
class Arrival:
    name: str
    at_s: float  # seconds from the latch
    conn: int
    kind: Kind
    time_ns: int


@dataclass
class Run:
    """What one scenario produced: the fake robot's record and the core's `stop` events."""

    label: str
    two: bool
    t0_ns: int  # just before the trigger
    latch_ns: int  # the `stop` event `latched` (or the shutdown request)
    received: tuple[ReceivedCommand, ...]
    stop_events: tuple[tuple[str, str | None, int], ...]  # (what, phase, t_ns)
    enabled: bool  # the fake arm at the end
    dragging: bool
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def kinds(self) -> dict[int, Kind]:
        return connection_kinds(self.received, self.two)

    def s(self, t_ns: int) -> float:
        return (t_ns - self.latch_ns) / 1e9

    def arrivals(self, name: str, after_ns: int | None = None) -> list[Arrival]:
        """The dashboard commands `name` that arrived from the trigger on (or after `after_ns`)."""
        start = self.t0_ns if after_ns is None else after_ns
        kinds = self.kinds
        return [
            Arrival(r.name, self.s(r.time_ns), r.connection_id, kinds[r.connection_id], r.time_ns)
            for r in self.received
            if r.port == "dashboard" and r.name == name and r.time_ns >= start
        ]

    def first(self, name: str) -> Arrival | None:
        found = self.arrivals(name)
        return found[0] if found else None

    def stop_commands(self, after_ns: int | None = None) -> list[Arrival]:
        start = self.t0_ns if after_ns is None else after_ns
        kinds = self.kinds
        return [
            Arrival(r.name, self.s(r.time_ns), r.connection_id, kinds[r.connection_id], r.time_ns)
            for r in self.received
            if r.port == "dashboard" and r.name in STOP_CLASS and r.time_ns >= start
        ]

    def event_s(self, what: str, phase: str | None = None) -> float | None:
        for w, p, t in self.stop_events:
            if w == what and (phase is None or p == phase) and t >= self.t0_ns:
                return self.s(t)
        return None

    def servojs(self) -> list[ReceivedCommand]:
        return [r for r in self.received if r.port == "motion" and r.name == "servoj"]

    def timeline(self) -> str:
        """For messages: every Stop command with its connection and time, and the events."""
        commands = [(a.name, f"{a.kind}{a.conn}", round(a.at_s, 3)) for a in self.stop_commands()]
        events = [(w, p, round(self.s(t), 3)) for w, p, t in self.stop_events if t >= self.t0_ns]
        return f"{self.label}: commands {commands}; stop events {events}; extra {self.extra}"


def collect(rig: DragRig, label: str, two: bool, t0_ns: int, latch_ns: int, **extra: Any) -> Run:
    snap = rig.fake.snapshot()
    events = tuple(
        (str(e.data.get("what")), e.data.get("phase"), e.t_ns) for e in rig.stop_events(0)
    )
    return Run(
        label=label,
        two=two,
        t0_ns=t0_ns,
        latch_ns=latch_ns,
        received=rig.fake.received(),
        stop_events=events,
        enabled=snap.enabled,
        dragging=snap.dragging,
        extra=dict(extra),
    )


# -- building rigs -------------------------------------------------------------------------------

BUILT: list[tuple[FakeRobot, bool]] = []  # every fake robot built here, for criterion 17


def make_rig(core_factory: CoreFactory, two: bool, **kwargs: Any) -> DragRig:
    """A core on a new fake robot with joint limits, every capability granted, attended, the
    reserved Stop connection configured when `two`. Not enabled yet (`prepare` does that)."""
    clock = Attendance()
    base = build(
        core_factory,
        robot_extra=dict(RESERVED) if two else None,
        attendance=clock,
        **kwargs,
    )
    rig = DragRig(base.rig, base.robot_id)
    rig.attendance = clock
    BUILT.append((rig.fake, two))
    return rig


def main_conn(rig: DragRig, two: bool) -> int:
    """The current main connection's number (the newest that polls `GetErrorID()`)."""
    kinds = connection_kinds(rig.fake.received(), two)
    mains = [
        r.connection_id
        for r in rig.fake.received()
        if r.port == "dashboard" and r.name == "geterrorid" and kinds[r.connection_id] == "main"
    ]
    assert mains, "no main connection yet"
    return mains[-1]


def reserved_conn(rig: DragRig) -> int:
    """The current reserved connection's number (the newest that has answered a poll)."""
    kinds = connection_kinds(rig.fake.received(), True)
    polled = [
        r.connection_id
        for r in rig.fake.received()
        if r.port == "dashboard" and r.name == "robotmode" and kinds[r.connection_id] == "reserved"
    ]
    assert polled, "no reserved connection yet"
    return polled[-1]


def wait_reserved_up(rig: DragRig, after_ns: int = 0) -> int:
    """M6 19.7: "two" is the reserved connection up, it has answered a poll: its up-check and at
    least one poll arrived (after `after_ns`), and the reply had time to go back."""

    def polled() -> int | None:
        kinds = connection_kinds(rig.fake.received(), True)
        counts: dict[int, int] = defaultdict(int)
        for r in rig.fake.received():
            if (
                r.port == "dashboard"
                and r.name == "robotmode"
                and kinds[r.connection_id] == "reserved"
                and r.time_ns > after_ns
            ):
                counts[r.connection_id] += 1
        ready = [conn for conn, n in counts.items() if n >= 2]
        return max(ready) if ready else None

    wait_until(lambda: polled() is not None, 6.0, "a poll answered on the reserved connection")
    time.sleep(0.02)
    conn = polled()
    assert conn is not None
    return conn


def prepare(rig: DragRig, two: bool, *, drag: bool = False) -> None:
    """Enable (and start drag mode of ours); with two connections, the reserved one up."""
    rig.enable()
    if drag:
        rig.start_drag()
    if two:
        wait_reserved_up(rig)


def server_stop(rig: DragRig, cause: str = "halt_failed") -> CommandResult:
    """A fault latch the server asks for (cause `halt_failed`, origin `server`, ruling 114(b))."""
    return rig.server_command(CommandKind.STOP, reason="test", cause=cause)


def submit_as(rig: DragRig, kind: CommandKind, origin: str) -> CommandResult:
    result: CommandResult = rig.core.submit(Command(rig.robot_id, kind, {}, origin, None))  # type: ignore[arg-type]
    return result


def latched_after(rig: DragRig, t0_ns: int) -> Event:
    return rig.wait_stop_event("latched", t0_ns, timeout_s=2.0)


def sleep_until_ns(deadline_ns: int) -> None:
    delay = (deadline_ns - time.perf_counter_ns()) / 1e9
    if delay > 0:
        time.sleep(delay)


def wait_window(latch_ns: int, window_s: float = WINDOW_S) -> None:
    sleep_until_ns(latch_ns + int(window_s * 1e9))


def wait_arrival(
    rig: MotionRig,
    name: str,
    after_ns: int,
    timeout_s: float,
    where: Callable[[ReceivedCommand], bool] | None = None,
) -> ReceivedCommand:
    def found() -> ReceivedCommand | None:
        for r in rig.fake.received():
            if (
                r.port == "dashboard"
                and r.name == name
                and r.time_ns > after_ns
                and (where is None or where(r))
            ):
                return r
        return None

    wait_until(lambda: found() is not None, timeout_s, f"{name} on the dashboard port")
    hit = found()
    assert hit is not None
    return hit


@dataclass(frozen=True)
class Held:
    """Both connections busy with a slow exchange (`hold_both`)."""

    reserved_ns: int  # the arrival of the reserved connection's slow poll
    main_ns: int  # the arrival of the main connection's slow GetErrorID()
    slow_s: float

    @property
    def first_free_ns(self) -> int:
        """When the first of the two is answered."""
        return min(self.reserved_ns, self.main_ns) + int(self.slow_s * 1e9)

    @property
    def main_free_ns(self) -> int:
        return self.main_ns + int(self.slow_s * 1e9)


def hold_both(rig: MotionRig, reserved: int, slow_s: float) -> Held:
    """M6 19.8: hold a Stop command back with two connections by holding BOTH: from now on every
    `RobotMode()` and `GetErrorID()` is answered `slow_s` late (below the 2.0 s reply timeout,
    so both connections stay up); waits until the reserved connection's poll and the main
    connection's `GetErrorID()` poll are both in flight. Polls come every 0.5 s on each, so the
    first of the two is answered at least `slow_s - 0.5` s after this returns."""
    rig.fake.faults.reply_delay_by_command = {"robotmode": slow_s, "geterrorid": slow_s}
    t = time.perf_counter_ns()
    a = wait_arrival(rig, "robotmode", t, 2.0, lambda r: r.connection_id == reserved)
    b = wait_arrival(rig, "geterrorid", t, 2.0, lambda r: r.connection_id != reserved)
    return Held(a.time_ns, b.time_ns, slow_s)
