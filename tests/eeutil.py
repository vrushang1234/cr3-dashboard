"""Rigs for the unit tests of the end-effector manager (M6 section 7; section 13.1).

The manager is tested through its public signature: a ``RegisterLink`` (here a scripted one), a
``facts`` callable, a ``publish`` callable, an event bus and an injected clock, with ``cycle``
called directly. Nothing here reads or replaces the manager's internals.

- ``FakeClock``: the manager's ``clock_ns`` and, through ``use_clock``, the clock of the fake
  robot's gripper model (``backend/sim/gripper.py`` reads ``time.perf_counter``), so the jaws move
  in the same simulated time as the manager.
- ``ModelLink``: answers every command as the fake robot does (``backend/sim/commands.py``): five
  master slots, the gripper model behind them. ``when`` replaces the answer of the next matching
  exchange(s) for the cases the model cannot produce.
- ``ScriptedLink``: a list of prepared answers, for exact sequences and malformed replies.
- ``Rig``: the manager with a guard around the link that checks, at every exchange, the rules
  that must hold whatever the test does: at most one exchange per ``cycle``; none while the facts
  of that cycle say the link is down or exchanges may not start; no write while the Stop latch is
  set; no command text outside the allow-list (``ALLOWED`` below, written from gripper.md 6 and
  protocol.md 10, not from the product).
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

import backend.sim.gripper as gripper_module
from backend.core.config import EndEffectorConfig
from backend.core.drivers import DhAg145Driver
from backend.core.end_effector import (
    EndEffectorFacts,
    EndEffectorManager,
    ExchangeOutcome,
)
from backend.core.events import Event, EventBus
from backend.core.snapshot import EndEffectorView
from backend.sim import FakeRobotConfig, Faults
from backend.sim.gripper import Gripper, NoReply

NS = 1_000_000_000
MS = 1_000_000
T0_NS = 1_000 * NS

# gripper.md 6 and protocol.md 10: what may be read and written, independent of the product.
READABLE_REGISTERS = frozenset({256, 257, 259, 512, 513, 514, 769})
WRITE_ALLOWED: dict[int, range] = {256: range(1, 2), 257: range(20, 101), 259: range(1001)}
COMMAND_NAMES = frozenset({"ModbusCreate", "ModbusClose", "GetHoldRegs", "SetHoldRegs"})

OK = ExchangeOutcome("ok")
REJECTED = ExchangeOutcome("rejected", error_id=-1)
TIMEOUT = ExchangeOutcome("timeout")
CLOSED = ExchangeOutcome("closed")
UNSENT = ExchangeOutcome("unsent")


def ok(body: str = "") -> ExchangeOutcome:
    return ExchangeOutcome("ok", body=body)


# -- the clock -----------------------------------------------------------------------------------


class FakeClock:
    """A ``perf_counter_ns`` the test moves; also stands in for the gripper module's ``time``."""

    def __init__(self, start_ns: int = T0_NS) -> None:
        self.now_ns = start_ns

    def __call__(self) -> int:
        return self.now_ns

    def perf_counter(self) -> float:
        return self.now_ns / NS

    def advance(self, seconds: float) -> None:
        self.now_ns += round(seconds * NS)

    def advance_to(self, t_ns: int) -> None:
        self.now_ns = max(self.now_ns, t_ns)


def use_clock(monkeypatch: pytest.MonkeyPatch, clock: FakeClock) -> None:
    """Drive the gripper model from ``clock`` (as tests/unit/sim/test_sim_gripper.py does)."""
    monkeypatch.setattr(gripper_module, "time", clock)


# -- command texts -------------------------------------------------------------------------------

_CALL = re.compile(r"^([A-Za-z]+)\((.*)\)$")


@dataclass(frozen=True, slots=True)
class Parsed:
    name: str
    args: tuple[str, ...]


def parse(command: str) -> Parsed:
    """Split ``Name(a,b,{c,d},e)`` into its name and arguments (braces kept together)."""
    match = _CALL.fullmatch(command)
    if match is None:
        raise AssertionError(f"not a command text: {command!r}")
    args: list[str] = []
    depth = 0
    current = ""
    for char in match.group(2):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        if char == "," and depth == 0:
            args.append(current)
            current = ""
        else:
            current += char
    if current or args:
        args.append(current)
    return Parsed(match.group(1), tuple(args))


def write_target(command: str) -> tuple[int, int, tuple[int, ...]] | None:
    """``(index, address, values)`` of a ``SetHoldRegs``, else None."""
    parsed = parse(command)
    if parsed.name != "SetHoldRegs":
        return None
    inner = parsed.args[3].strip()[1:-1]
    values = tuple(int(v) for v in inner.split(",")) if inner else ()
    return int(parsed.args[0]), int(parsed.args[1]), values


def read_target(command: str) -> tuple[int, int, int] | None:
    """``(index, address, count)`` of a ``GetHoldRegs``, else None."""
    parsed = parse(command)
    if parsed.name != "GetHoldRegs":
        return None
    return int(parsed.args[0]), int(parsed.args[1]), int(parsed.args[2])


def allow_list_problem(command: str) -> str | None:
    """Why ``command`` breaks the allow-list of gripper.md 6 and protocol.md 10, or None."""
    parsed = parse(command)
    if parsed.name not in COMMAND_NAMES:
        return f"{parsed.name} is not a Modbus command of this project"
    if parsed.name == "SetHoldRegs":
        target = write_target(command)
        assert target is not None
        _, address, values = target
        if parsed.args[2] != str(len(values)) or len(values) != 1:
            return "a write is always of one register"
        if address not in WRITE_ALLOWED or values[0] not in WRITE_ALLOWED[address]:
            return f"register {address} written with {values}"
        if parsed.args[4:] != ("U16",):
            return "a write is always U16"
    if parsed.name == "GetHoldRegs":
        target = read_target(command)
        assert target is not None
        _, address, count = target
        if not 1 <= count <= 4:
            return f"count {count}"
        if any(r not in READABLE_REGISTERS for r in range(address, address + count)):
            return f"read of {address}..{address + count - 1}"
        if parsed.args[3:] != ("U16",):
            return "a read is always U16"
    if parsed.name == "ModbusCreate" and parsed.args[:2] != ("127.0.0.1", "60000"):
        return "a master is always created on 127.0.0.1:60000"
    return None


# -- what the manager hands the link ------------------------------------------------------------


@dataclass(slots=True)
class Call:
    command: str
    write: bool
    origin: str
    start_ns: int
    end_ns: int = 0
    outcome: ExchangeOutcome | None = None
    cycle: int = -1  # the rig's cycle number, -1 outside a cycle (release)


Answer = ExchangeOutcome | Callable[[str], ExchangeOutcome]
Matcher = str | Callable[[str], bool]


def _matches(matcher: Matcher, command: str) -> bool:
    return command.startswith(matcher) if isinstance(matcher, str) else matcher(command)


@dataclass(slots=True)
class _Override:
    matcher: Matcher
    answer: Answer
    times: int  # -1: always


class ModelLink:
    """Answers as the fake robot does: five master slots and the gripper model behind them.

    ``exchange_s`` of simulated time passes during every answered exchange. ``when(match,
    answer, times)`` answers the next ``times`` matching exchanges with ``answer`` instead of
    the model (``times=-1``: every one); an ``unsent`` answer never reaches the model, like a
    job given up on.
    """

    def __init__(
        self,
        clock: FakeClock,
        *,
        exchange_s: float = 0.005,
        slave_id: int = 1,
        **gripper_config: Any,
    ) -> None:
        self.clock = clock
        self.exchange_s = exchange_s
        self.faults = Faults()
        self.gripper = Gripper(
            FakeRobotConfig(gripper_slave_id=slave_id, **gripper_config), self.faults
        )
        self.slaves: list[int | None] = [None] * 5
        self.create_fails = False
        self._overrides: list[_Override] = []

    # -- scripting -----------------------------------------------------------------------------

    def when(self, matcher: Matcher, answer: Answer, times: int = 1) -> None:
        self._overrides.append(_Override(matcher, answer, times))

    def clear_overrides(self) -> None:
        self._overrides.clear()

    def leak(self, *indices: int) -> None:
        """Masters allocated by someone else (another run, a killed server)."""
        for index in indices:
            self.slaves[index] = 99

    # -- the link ------------------------------------------------------------------------------

    def answer(self, command: str) -> ExchangeOutcome:
        for override in self._overrides:
            if override.times != 0 and _matches(override.matcher, command):
                if override.times > 0:
                    override.times -= 1
                answer = override.answer
                result = answer(command) if callable(answer) else answer
                if result.kind != "unsent":
                    self.clock.advance(self.exchange_s)
                return result
        self.clock.advance(self.exchange_s)
        try:
            return self._model(command)
        except NoReply:
            return TIMEOUT

    def _model(self, command: str) -> ExchangeOutcome:
        parsed = parse(command)
        args = parsed.args
        if parsed.name == "ModbusCreate":
            if self.create_fails:
                return REJECTED
            for index, held in enumerate(self.slaves):
                if held is None:
                    self.slaves[index] = int(args[2])
                    self.gripper.master_created(index)
                    return ok(str(index))
            return REJECTED
        if parsed.name == "ModbusClose":
            index = int(args[0])
            if 0 <= index < 5:
                self.slaves[index] = None
                self.gripper.master_closed(index)
            return OK
        if parsed.name == "GetHoldRegs":
            index, address, count = (int(a) for a in args[:3])
            if not self._reaches(index, args[3:]):
                return REJECTED
            values = self.gripper.read(index, address, count, self.clock.advance)
            return REJECTED if values is None else ok(",".join(str(v) for v in values))
        if parsed.name == "SetHoldRegs":
            target = write_target(command)
            assert target is not None
            index, address, values = target
            if not self._reaches(index, args[4:]):
                return REJECTED
            written = self.gripper.write(index, address, list(values), self.clock.advance)
            return OK if written else REJECTED
        raise AssertionError(f"the fake robot would not know {command!r}")

    def _reaches(self, index: int, type_args: tuple[str, ...]) -> bool:
        held = self.slaves[index] if 0 <= index < 5 else None
        return held == self.gripper.slave_id and type_args in ((), ("U16",))

    @property
    def masters_held(self) -> int:
        return sum(held is not None for held in self.slaves)


class ScriptedLink:
    """Prepared answers, one per exchange, in order. An exchange beyond the script gets
    ``default`` (an assertion error when it is None: the test did not expect it)."""

    def __init__(
        self,
        clock: FakeClock,
        answers: Iterable[Answer] = (),
        *,
        default: Answer | None = None,
        exchange_s: float = 0.005,
    ) -> None:
        self.clock = clock
        self.answers: deque[Answer] = deque(answers)
        self.default = default
        self.exchange_s = exchange_s

    def add(self, *answers: Answer) -> None:
        self.answers.extend(answers)

    def answer(self, command: str) -> ExchangeOutcome:
        if self.answers:
            answer = self.answers.popleft()
        elif self.default is not None:
            answer = self.default
        else:
            raise AssertionError(f"unexpected exchange {command!r}")
        result = answer(command) if callable(answer) else answer
        if result.kind != "unsent":
            self.clock.advance(self.exchange_s)
        return result


# -- the facts -----------------------------------------------------------------------------------


@dataclass(slots=True)
class Facts:
    """The core's facts as the test sets them; every read is remembered."""

    link_up: bool = True
    powered: bool = True
    may_exchange: bool = True
    stop_latched: bool = False
    session_enabled: bool = False
    dashboard_connection: int = 1
    last: EndEffectorFacts | None = None
    reads: int = 0

    def __call__(self) -> EndEffectorFacts:
        self.reads += 1
        self.last = EndEffectorFacts(
            link_up=self.link_up,
            powered=self.powered,
            may_exchange=self.may_exchange,
            stop_latched=self.stop_latched,
            session_enabled=self.session_enabled,
            dashboard_connection=self.dashboard_connection,
        )
        return self.last

    def drop_link(self) -> None:
        """The dashboard link is lost; the next connection gets the next number."""
        self.link_up = False
        self.dashboard_connection += 1

    def link_back(self) -> None:
        self.link_up = True


# -- the rig ------------------------------------------------------------------------------------


Link = ModelLink | ScriptedLink


@dataclass
class Rig:
    """One manager over a scripted link, with the guard of the module docstring."""

    link: Link
    clock: FakeClock
    data_dir: Path
    config: EndEffectorConfig = field(default_factory=lambda: EndEffectorConfig(driver="dh_ag145"))
    robot_id: str = "cr3"
    host: str = "127.0.0.1"
    simulated: bool = True
    drop_on_timeout: bool = True  # a timed-out exchange costs the dashboard link (gripper.md 4)
    facts: Facts = field(default_factory=Facts)
    events: EventBus = field(default_factory=EventBus)

    def __post_init__(self) -> None:
        self.calls: list[Call] = []
        self.published: list[EndEffectorView] = []
        self.cycles = 0
        self._in_cycle = False
        self._this_cycle = 0
        self.violations: list[str] = []
        self.manager = self.build()

    def build(self) -> EndEffectorManager:
        """A manager over this rig's link, facts and data directory (also used for restarts)."""
        return EndEffectorManager(
            DhAg145Driver(),
            self.config,
            robot_id=self.robot_id,
            host=self.host,
            simulated=self.simulated,
            data_dir=self.data_dir,
            link=self,
            facts=self.facts,
            publish=self.published.append,
            events=self.events,
            clock_ns=self.clock,
            sleep=self._sleep,
        )

    def restart(self, **changes: Any) -> EndEffectorManager:
        """A new manager (a server restart) over the same link and data directory."""
        for name, value in changes.items():
            setattr(self, name, value)
        self.manager = self.build()
        return self.manager

    @staticmethod
    def _sleep(seconds: float) -> None:
        raise AssertionError(f"cycle() must not sleep (asked for {seconds} s)")

    # -- the guarded link ----------------------------------------------------------------------

    def exchange(self, command: str, *, write: bool, origin: str) -> ExchangeOutcome:
        call = Call(
            command, write, origin, self.clock(), cycle=self.cycles if self._in_cycle else -1
        )
        self.calls.append(call)
        if self._in_cycle:
            self._this_cycle += 1
            facts = self.facts.last
            assert facts is not None
            if self._this_cycle > 1:
                self.violations.append(f"two exchanges in cycle {self.cycles}: {command}")
            if not (facts.link_up and facts.may_exchange):
                self.violations.append(f"exchange while not allowed ({facts}): {command}")
            if write and facts.stop_latched:
                self.violations.append(f"write while the Stop latch is set: {command}")
        problem = allow_list_problem(command)
        if problem is not None:
            self.violations.append(f"{command}: {problem}")
        if write != (parse(command).name == "SetHoldRegs"):
            self.violations.append(f"{command} handed over with write={write}")
        outcome = self.link.answer(command)
        call.end_ns = self.clock()
        call.outcome = outcome
        if self.drop_on_timeout and outcome.kind in ("timeout", "closed"):
            self.facts.drop_link()
        assert not self.violations, self.violations
        return outcome

    # -- driving -------------------------------------------------------------------------------

    def cycle(self) -> int:
        self._in_cycle = True
        self._this_cycle = 0
        try:
            due = self.manager.cycle()
        finally:
            self._in_cycle = False
            self.cycles += 1
        assert not self.violations, self.violations
        return due

    def run_for(self, seconds: float) -> None:
        """Cycle as the manager's thread would, jumping the clock to each due time, for
        ``seconds`` of simulated time; the last cycle runs at the end time."""
        end_ns = self.clock() + round(seconds * NS)
        idle = 0
        while self.clock() < end_ns:
            idle = self._step(end_ns, idle)
        self.cycle()

    def run_until(self, condition: Callable[[], bool], *, within_s: float) -> float:
        """Run until ``condition`` holds after a cycle; the simulated seconds it took."""
        start_ns = self.clock()
        end_ns = start_ns + round(within_s * NS)
        idle = 0
        while True:
            if self.clock() >= end_ns:
                self.cycle()
                if condition():
                    break
                raise AssertionError(f"not reached within {within_s} s: {self.view()}")
            idle = self._step(end_ns, idle, condition)
            if idle < 0:
                break
        return (self.clock() - start_ns) / NS

    def _step(self, end_ns: int, idle: int, condition: Callable[[], bool] | None = None) -> int:
        before_ns = self.clock()
        due = self.cycle()
        if condition is not None and condition():
            return -1
        if due > self.clock():
            self.clock.advance_to(min(due, end_ns))
            return 0
        if self.clock() == before_ns:  # no time passed, and the manager wants to run at once
            if idle > 200:
                raise AssertionError(
                    "the manager asks to run again at once, over and over, while no time "
                    f"passes (a busy loop); last exchanges: {self.commands()[-3:]}"
                )
            return idle + 1
        return 0

    # -- what happened -------------------------------------------------------------------------

    def view(self) -> EndEffectorView:
        return self.manager.view()

    @property
    def confirmation(self) -> Path:
        """Where gripper.md 5 puts this robot's stored direction confirmation."""
        directory = self.data_dir / "state" / "end-effector"
        if self.simulated:
            directory = directory / "sim"
        return directory / f"{self.robot_id}.json"

    @property
    def model(self) -> ModelLink:
        assert isinstance(self.link, ModelLink)
        return self.link

    def commands(self, since: int = 0) -> list[str]:
        return [call.command for call in self.calls[since:]]

    def writes(self, since: int = 0) -> list[str]:
        return [call.command for call in self.calls[since:] if call.write]

    def all_events(self) -> tuple[Event, ...]:
        events, _ = self.events.since(0, limit=100_000)
        return events

    def ee_events(self) -> list[tuple[str, str | None]]:
        """``(what, reason)`` of every ``end_effector`` event, oldest first."""
        return [
            (event.data["what"], event.data.get("reason"))
            for event in self.all_events()
            if event.kind == "end_effector"
        ]

    def whats(self) -> list[str]:
        return [what for what, _ in self.ee_events()]

    def notices(self) -> list[Event]:
        return [event for event in self.all_events() if event.kind == "notice"]

    # -- common procedures ---------------------------------------------------------------------

    def connect_ok(self, *, within_s: float = 2.0) -> None:
        assert self.manager.connect() is None
        self.run_until(lambda: self.view().comms == "ok", within_s=within_s)

    def home_ok(self, *, within_s: float = 5.0) -> None:
        assert self.manager.home() is None
        self.run_until(lambda: not self.view().homing, within_s=within_s)
        assert self.view().homed is True, self.ee_events()


def status_body(init: int, grasp: int, position: int) -> str:
    return f"{init},{grasp},{position}"


def connect_script(
    *,
    index: int = 0,
    status: str = "1,1,1000",
    force: str = "50",
    reference: str = "1000",
    direction: str = "0",
) -> list[Answer]:
    """The answers of a successful open procedure (gripper.md 3 steps 2, 4 and 5)."""
    return [ok(str(index)), ok(status), ok(force), ok(reference), ok(direction)]


def connect_commands(index: int = 0, slave_id: int = 1) -> list[str]:
    """The commands of an open procedure from step 2 (gripper.md 3)."""
    return [
        f"ModbusCreate(127.0.0.1,60000,{slave_id},1)",
        f"GetHoldRegs({index},512,3,U16)",
        f"GetHoldRegs({index},257,1,U16)",
        f"GetHoldRegs({index},259,1,U16)",
        f"GetHoldRegs({index},769,1,U16)",
    ]
