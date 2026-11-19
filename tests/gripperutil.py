"""The gripper through the real core against the fake robot, for the tests of M6 8.3 (T6.11).

Everything here uses public interfaces only: `RobotCore.submit`, `snapshot`,
`diagnostics_view`, `release_end_effector`, the event bus, and the fake robot's public API
(`received()`, `snapshot()`, its controls `set_gripper_object`, `reset_gripper`,
`leak_modbus_masters`, and its faults). Times are `time.perf_counter_ns()` readings in this one
process: the event bus (`Event.t_ns`) and the fake robot's record of arrivals
(`ReceivedCommand.time_ns`) compare directly.

`GripperRigs` builds cores with the DH gripper configured (`robots[].end_effector`), which the
shared `core_factory` does not do; it stops every core it built, and its owner (a fixture of each
test file) checks afterwards that no fake robot it used recorded a forbidden gripper write.

Written from the specification only: `gripper.md` 1 to 10, `core.md` 4.4, 7.3 to 7.5 and 12,
M6 sections 1, 2, 7, 8.3 and 13, `fake-robot.md` 9, BOARD.md rulings 3, 8, 19, 85, 86, 114,
117, 120, 121, 123 and 124.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from backend.core.capabilities import ALL_CAPABILITIES, Capability
from backend.core.drivers import Command, CommandResult, DhAg145Driver
from backend.core.events import Event, EventBus
from backend.core.robot_core import DOBOT_CR_V3_DRIVER
from backend.core.snapshot import EndEffectorView
from backend.core.state_machine import CommandKind, RobotState
from backend.sim import FakeRobot, FakeRobotConfig
from backend.sim.records import ReceivedCommand
from tests.conftest import CoreRig, FakeRobotFactory
from tests.coreutil import config_document, make_config, robot_entry
from tests.dragutil import Attendance
from tests.motionutil import WIDE_LIMITS, fake_config
from tests.support import wait_until

# The four Modbus commands as the fake robot names them (lower case, protocol.md 4.4).
MODBUS = frozenset({"modbuscreate", "modbusclose", "getholdregs", "setholdregs"})
GRIPPER_COMMANDS = (
    CommandKind.GRIPPER_CONNECT,
    CommandKind.GRIPPER_HOME,
    CommandKind.GRIPPER_MOVE,
    CommandKind.GRIPPER_SET_FORCE,
)
# Parameters that make each gripper command well formed (M6 section 8.3).
GRIPPER_PARAMS: dict[CommandKind, dict[str, Any]] = {
    CommandKind.GRIPPER_CONNECT: {},
    CommandKind.GRIPPER_HOME: {"confirmation_ok": True},
    CommandKind.GRIPPER_MOVE: {"opening_permille": 500, "force_percent": None},
    CommandKind.GRIPPER_SET_FORCE: {"force_percent": 50},
}

# gripper.md 2 (the specified values).
MODBUS_REPLY_TIMEOUT_S = 1.0
POLL_IDLE_S = 0.5
POLL_ACTIVE_S = 0.1
CONNECT_TIMEOUT_S = 10.0
MOVE_MIN_INTERVAL_S = 0.25
FAILURES_TO_DOWN = 3

CLIENT = "tab-a"
# A fast fake robot (slow operations 20 times faster; the jaws too) whose follower soft limits
# are the configured ones.
FAKE = fake_config()
GRIPPER = {"driver": "dh_ag145"}


def gripper_fake(**overrides: Any) -> FakeRobotConfig:
    """The default fake robot of these tests with `overrides` (gripper fields, initial state)."""
    return fake_config(**overrides)


def confirmation_file(data_dir: Path, robot_id: str, *, simulated: bool = True) -> Path:
    """gripper.md 5: where the stored direction confirmation lives."""
    folder = data_dir / "state" / "end-effector"
    return (folder / "sim" if simulated else folder) / f"{robot_id}.json"


def write_target(text: str) -> tuple[int, int] | None:
    """(register, value) of a one-register `SetHoldRegs(<index>,<addr>,1,{<v>},U16)`."""
    if not text.lower().startswith("setholdregs("):
        return None
    inner = text[text.index("(") + 1 : text.rindex(")")]
    head, _, rest = inner.partition("{")
    values, _, _ = rest.partition("}")
    parts = [p.strip() for p in head.split(",") if p.strip()]
    return int(parts[1]), int(values.split(",")[0])


def read_target(text: str) -> tuple[int, int, int] | None:
    """(index, register, count) of a `GetHoldRegs(<index>,<addr>,<count>,U16)`."""
    if not text.lower().startswith("getholdregs("):
        return None
    parts = [p.strip() for p in text[text.index("(") + 1 : text.rindex(")")].split(",")]
    return int(parts[0]), int(parts[1]), int(parts[2])


def close_index(text: str) -> int | None:
    if not text.lower().startswith("modbusclose("):
        return None
    return int(text[text.index("(") + 1 : text.rindex(")")])


def ee_threads(robot_id: str | None = None) -> list[str]:
    """The names of the live end-effector threads (`cr3-ee-<id>`, gripper.md 1)."""
    prefix = "cr3-ee-" if robot_id is None else f"cr3-ee-{robot_id}"
    return [t.name for t in threading.enumerate() if t.name.startswith(prefix)]


class GripperRig:
    """A `RobotCore` with the DH gripper configured, on a fake robot."""

    def __init__(self, rig: CoreRig, robot_id: str, attendance: Attendance) -> None:
        self.rig = rig
        self.core = rig.core
        self.fake = rig.fake
        self.events = rig.events
        self.data_dir = rig.data_dir
        self.robot_id = robot_id
        self.attendance = attendance

    # -- commands -------------------------------------------------------------------------------

    def submit(
        self, kind: CommandKind, *, origin: str = "operator", **params: Any
    ) -> CommandResult:
        client = CLIENT if origin == "operator" else None
        result: CommandResult = self.core.submit(
            Command(self.robot_id, kind, params, origin, client)  # type: ignore[arg-type]
        )
        return result

    def connect(self, timeout_s: float = 5.0) -> int:
        """Connect gripper, accepted, until `comms` is ok; returns the time just before it."""
        t0 = time.perf_counter_ns()
        result = self.submit(CommandKind.GRIPPER_CONNECT)
        assert result.accepted, result
        wait_until(lambda: self.ee().comms == "ok", timeout_s, "the gripper connected")
        return t0

    def home(self, timeout_s: float = 6.0) -> int:
        """Home with its confirmation from an arm at rest, until homed; returns the time before."""
        self.wait_at_rest()
        t0 = time.perf_counter_ns()
        result = self.submit(CommandKind.GRIPPER_HOME, confirmation_ok=True)
        assert result.accepted, result
        wait_until(
            lambda: self.ee().homed is True and not self.ee().homing, timeout_s, "the gripper homed"
        )
        return t0

    def move(self, opening_permille: Any, force_percent: Any = None) -> CommandResult:
        return self.submit(
            CommandKind.GRIPPER_MOVE, opening_permille=opening_permille, force_percent=force_percent
        )

    def set_force(self, force_percent: Any) -> CommandResult:
        return self.submit(CommandKind.GRIPPER_SET_FORCE, force_percent=force_percent)

    def enable(self) -> None:
        """Enable with its confirmation; wait for ENABLED_IDLE and the motion link."""
        self.wait_at_rest()
        result = self.submit(CommandKind.ENABLE, confirmation_ok=True)
        assert result.accepted, result
        self.wait_no_operation()
        self.wait_state(RobotState.ENABLED_IDLE)
        wait_until(lambda: self.snap().motion_link.state.value == "up", 5.0, "motion link up")

    def disable(self) -> None:
        result = self.submit(CommandKind.DISABLE)
        assert result.accepted, result
        self.wait_no_operation()
        self.wait_state(RobotState.DISABLED)

    def stop(self) -> CommandResult:
        return self.submit(CommandKind.STOP, reason="test")

    def clear_stop(self) -> None:
        wait_until(
            lambda: (
                self.snap().control.stop.phase is not None
                and self.snap().control.stop.phase.value == "at_rest"
            ),
            8.0,
            "the stop sequence at rest",
        )
        result = self.submit(CommandKind.CLEAR_STOP)
        assert result.accepted, result
        self.wait_no_operation()
        wait_until(lambda: not self.snap().control.stop.latched, 3.0, "latch cleared")

    def reconnect_dashboard(self, timeout_s: float = 8.0) -> int:
        """Drop the dashboard connection on the fake robot and wait until the core is connected
        again (a new dashboard connection, links up); returns the time just before the drop."""
        before = self.snap().health.dashboard_connections
        t0 = time.perf_counter_ns()
        self.fake.drop_connections("dashboard")
        wait_until(
            lambda: (
                self.snap().health.dashboard_connections > before
                and self.snap().state is not RobotState.DISCONNECTED
            ),
            timeout_s,
            "the dashboard link back up",
        )
        return t0

    def hold(self, motion_id: str, seconds: float) -> int:
        """Keep `motion_id` alive with heartbeats every 50 ms (absolute `perf_counter`
        deadlines) for `seconds` or until it has ended, then release it and wait until no
        motion is active; returns the time the release was submitted."""
        start = time.perf_counter()
        deadline = start
        while time.perf_counter() - start < seconds and self.snap().control.motion is not None:
            deadline += 0.05
            delay = deadline - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            self.submit(
                CommandKind.MOTION_HEARTBEAT,
                motion_id=motion_id,
                effective_ns=time.perf_counter_ns(),
            )
        released_ns = time.perf_counter_ns()
        self.submit(CommandKind.MOTION_STOP, motion_id=motion_id, reason="released")
        wait_until(lambda: self.snap().control.motion is None, 5.0, "the motion over")
        return released_ns

    def jog(self, joint: int = 1, direction: int = 1) -> str:
        """`jog_start`, accepted; returns the motion id (the caller keeps it alive)."""
        motion_id = f"m-{secrets.token_hex(6)}"
        result = self.submit(
            CommandKind.JOG_START,
            motion_id=motion_id,
            joint=joint,
            direction=direction,
            effective_ns=time.perf_counter_ns(),
            late=False,
        )
        assert result.accepted, result
        return motion_id

    def jog_for(self, seconds: float, joint: int = 1, direction: int = 1) -> tuple[int, int]:
        """A jog held for `seconds` and released; returns (just before `jog_start`, the moment
        no motion is active any more)."""
        t0 = time.perf_counter_ns()
        motion_id = self.jog(joint, direction)
        self.hold(motion_id, seconds)
        return t0, time.perf_counter_ns()

    def cartesian_step(self) -> None:
        """A 10 mm Cartesian step along base z from an arm at rest, planned, run to its end and
        idle again."""
        self.wait_at_rest()
        plan_id = secrets.token_urlsafe(24)
        result = self.submit(
            CommandKind.PLAN_STEP,
            plan_id=plan_id,
            frame="base",
            axis="z",
            direction=1,
            step=10.0,
            client_id=CLIENT,
        )
        assert result.accepted, result
        wait_until(
            lambda: (self.core.plan(plan_id) or {}).get("status") in ("ready", "refused"),
            10.0,
            "the step plan",
        )
        plan = self.core.plan(plan_id)
        assert plan is not None
        assert plan["status"] == "ready", plan
        motion_id = f"s-{secrets.token_hex(6)}"
        run = self.submit(
            CommandKind.RUN_PLAN,
            motion_id=motion_id,
            plan_id=plan_id,
            effective_ns=time.perf_counter_ns(),
            late=False,
            plan_ok=True,
        )
        assert run.accepted, run
        self.hold(motion_id, 5.0)
        self.wait_state(RobotState.ENABLED_IDLE)

    # -- observation ----------------------------------------------------------------------------

    def snap(self) -> Any:
        return self.core.snapshot()

    def ee(self) -> EndEffectorView:
        view = self.snap().end_effector
        assert view is not None, "a robot with an end effector has an end-effector view"
        return view

    def wait_ee(
        self, predicate: Callable[[EndEffectorView], bool], timeout_s: float, what: str
    ) -> None:
        wait_until(lambda: predicate(self.ee()), timeout_s, what)

    def wait_state(self, state: RobotState, timeout_s: float = 6.0) -> None:
        wait_until(lambda: self.snap().state is state, timeout_s, f"state {state.value}")

    def wait_at_rest(self, timeout_s: float = 6.0) -> None:
        wait_until(lambda: self.snap().control.at_rest, timeout_s, "the core reports at rest")

    def wait_no_operation(self, timeout_s: float = 8.0) -> None:
        wait_until(lambda: self.snap().control.operation is None, timeout_s, "no operation")

    def modbus(self, after_ns: int = 0, before_ns: int | None = None) -> list[ReceivedCommand]:
        """The Modbus commands the fake robot received after `after_ns` (and not after
        `before_ns`), on any dashboard connection, in order of arrival."""
        return [
            r
            for r in self.fake.received()
            if r.port == "dashboard"
            and r.name in MODBUS
            and r.time_ns > after_ns
            and (before_ns is None or r.time_ns <= before_ns)
        ]

    def modbus_texts(self, after_ns: int = 0, before_ns: int | None = None) -> list[str]:
        return [r.text for r in self.modbus(after_ns, before_ns)]

    def writes(self, after_ns: int = 0) -> list[str]:
        return [r.text for r in self.modbus(after_ns) if r.name == "setholdregs"]

    def wait_modbus(
        self,
        predicate: Callable[[ReceivedCommand], bool],
        after_ns: int,
        timeout_s: float,
        what: str,
    ) -> ReceivedCommand:
        wait_until(lambda: any(predicate(r) for r in self.modbus(after_ns)), timeout_s, what)
        return next(r for r in self.modbus(after_ns) if predicate(r))

    def all_events(self) -> list[Event]:
        events, _ = self.events.since(0, limit=10000)
        return list(events)

    def ee_events(self, what: str | None = None, after_ns: int = 0) -> list[Event]:
        return [
            e
            for e in self.all_events()
            if e.kind == "end_effector"
            and e.t_ns >= after_ns
            and (what is None or e.data.get("what") == what)
        ]

    def ee_whats(self, after_ns: int = 0) -> list[str]:
        return [str(e.data["what"]) for e in self.ee_events(after_ns=after_ns)]

    def events_of(self, kind: str, after_ns: int = 0) -> list[Event]:
        return [e for e in self.all_events() if e.kind == kind and e.t_ns >= after_ns]

    def stop_event(self, what: str, after_ns: int = 0) -> Event | None:
        for event in self.events_of("stop", after_ns):
            if event.data.get("what") == what:
                return event
        return None

    def masters(self) -> int:
        """How many Modbus masters the fake controller holds."""
        return sum(self.fake.snapshot().modbus_masters)

    def gripper_writes(self) -> int:
        return self.fake.snapshot().gripper_writes_total

    def confirmation(self) -> Mapping[str, Any] | None:
        path = confirmation_file(self.data_dir, self.robot_id)
        if not path.exists():
            return None
        data: Mapping[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return data


class GripperRigs:
    """Builds `GripperRig`s; `close()` stops every core it built."""

    def __init__(self, tmp_path: Path, fake_robot_factory: FakeRobotFactory) -> None:
        self._tmp_path = tmp_path
        self._fakes = fake_robot_factory
        self.rigs: list[GripperRig] = []
        self.fakes: list[FakeRobot] = []

    def make(
        self,
        *,
        robot_id: str = "r0",
        granted: frozenset[Capability] = ALL_CAPABILITIES,
        simulated: bool = True,
        fake: FakeRobot | None = None,
        fake_config: FakeRobotConfig = FAKE,
        end_effector: Mapping[str, Any] | None = GRIPPER,
        robot_extra: Mapping[str, Any] | None = None,
        data_dir: Path | None = None,
        limits: Sequence[Sequence[float]] | None = WIDE_LIMITS,
        idle_disable_s: float | None = None,
        attendance: Attendance | None = None,
        wait: RobotState | None = RobotState.DISABLED,
    ) -> GripperRig:
        """A started core on `fake` (a new one unless given); `end_effector` None: no gripper."""
        if fake is None:
            fake = self._fakes(fake_config)
        if fake not in self.fakes:
            self.fakes.append(fake)
        extra: dict[str, Any] = dict(robot_extra or {})
        if limits is not None:
            extra["joint_limits_deg"] = [list(pair) for pair in limits]
        if end_effector is not None:
            extra["end_effector"] = dict(end_effector)
        entry = robot_entry(
            robot_id,
            "127.0.0.1",
            address={
                "dashboard_port": fake.dashboard_port,
                "motion_port": fake.motion_port,
                "feedback_port": fake.feedback_port,
            },
            alarm_refresh_s=0.5,
            **extra,
        )
        config = make_config(
            self._tmp_path / f"cfg{len(self.rigs)}", config_document(robots=[entry])
        )
        if idle_disable_s is not None:  # the schema's minimum is 60 s; tests shorten it
            server = config.server.model_copy(update={"idle_disable_s": idle_disable_s})
            config = config.model_copy(update={"server": server})
        events = EventBus()
        folder = data_dir if data_dir is not None else self._tmp_path / "data"
        clock = attendance if attendance is not None else Attendance()
        core = DOBOT_CR_V3_DRIVER.create(
            config.robots[0],
            config=config,
            granted=granted,
            simulated=simulated,
            events=events,
            data_dir=folder,
            end_effector=DhAg145Driver() if end_effector is not None else None,
            attendance=clock,
        )
        rig = GripperRig(CoreRig(core, events, fake, config, folder), robot_id, clock)
        self.rigs.append(rig)
        core.start()
        if wait is not None:
            rig.wait_state(wait, 8.0)
        return rig

    def stop_core(self, rig: GripperRig) -> None:
        rig.core.stop()

    def close(self) -> None:
        for rig in self.rigs:
            rig.core.stop()

    def forbidden_writes(self) -> dict[int, int]:
        """`gripper_forbidden_writes` of every fake robot used, by its dashboard port."""
        return {f.dashboard_port: f.snapshot().gripper_forbidden_writes for f in self.fakes}


def stays(predicate: Callable[[], bool], seconds: float, what: str) -> None:
    """`predicate` holds at every check for `seconds` (for things that must NOT happen)."""
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        assert predicate(), what
        time.sleep(0.005)
