"""Motion through the real core against the fake robot, for the fault tests of M5.

Everything here uses public interfaces only: `RobotCore.submit`, `snapshot`, `plan`,
`diagnostics_view`, the event bus, and the fake robot's public API (`received()`, `snapshot()`,
its setters and faults). Times are `time.perf_counter_ns()` readings: the event bus
(`Event.t_ns`), the motion records (`*_ns`) and the fake robot's record of arrivals
(`ReceivedCommand.time_ns`) all use that clock in this one process, so they compare directly.

Written from the specification only (`motion.md` 4 to 12, `core.md` 7, `M5-phase3-motion.md` 7.1
and 10, `fake-robot.md`, `BOARD.md` rulings 1 to 76).
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from backend.core.drivers import Command, CommandResult
from backend.core.events import Event
from backend.core.snapshot import LinkState, RobotSnapshot, StopPhase
from backend.core.state_machine import CommandKind, RobotState
from backend.sim import FakeRobotConfig
from backend.sim.records import ReceivedCommand
from tests.conftest import CoreFactory, CoreRig
from tests.support import wait_until

Joints = tuple[float, float, float, float, float, float]

# motion.md 2 (the provisional values; a simulated robot always uses them, motion.md 16)
TICK_S = 0.030
FEEDBACK_PERIOD_S = 0.008  # the fake robot's default packet period
SETTLE_TIMEOUT_S = 1.0
STOP_PLANNED_TIMEOUT_S = 1.5  # Stop rung 1
STOP_RESET_TIMEOUT_S = 1.0  # rung 2
STOP_DISABLE_TIMEOUT_S = 1.5  # rung 3
HEARTBEAT_TIMEOUT_S = 0.300
GUARD_MARGIN_DEG = 2.0
GUARD_LAG_S = 0.30
GUARD_CEILING_DEG = 10.0
STALE_SILENCE_S = 0.25  # core.md 4.3: no byte for this long closes the feedback link

# "No ServoJ later than one tick after the event that forbids it". The product can see a change
# of the robot at the earliest in the next packet; its loop then needs at most one tick. The rest
# is scheduling slack on this machine (every test that uses these runs in the serial pass).
SLACK_S = 0.020
ONE_TICK_S = TICK_S + SLACK_S
ONE_TICK_AFTER_PACKET_S = FEEDBACK_PERIOD_S + ONE_TICK_S
F1_STALE_S = 0.100  # core.md 4.3 F1: a view older than this is not fresh (motion.md 7, R9)

# The Stop sequence (motion.md 12) is advanced by the supervisor every 20 ms, and a STOP job waits
# for the request in flight on the dashboard connection.
SUPERVISOR_S = 0.020
RUNG_TOLERANCE_S = 0.1
# Rulings 74, 76 and 77: a fault latch asks for ResetRobot() with the latch itself, and the
# command is written no earlier than one tick period (30 ms) after the last ServoJ, so that the
# reset reaches the robot after it. It therefore arrives 30 to about 35 ms after the latch; the
# bound is that tick period plus one supervisor cycle plus this machine's scheduling slack.
RESET_AFTER_SERVOJ_S = 0.030
RESET_AT_LATCH_S = RESET_AFTER_SERVOJ_S + SUPERVISOR_S + SLACK_S
# Ruling 76: from a fault latch, DisableRobot() after the reset rung and the E-stop instruction
# after the disable rung, both timed from the latch.
FAULT_DISABLE_AFTER_S = STOP_RESET_TIMEOUT_S
FAULT_ESTOP_AFTER_S = STOP_RESET_TIMEOUT_S + STOP_DISABLE_TIMEOUT_S
QUERIES = frozenset({"robotmode", "geterrorid", "getangle", "getpose"})

# Configured limits far from the default start position on every joint (J3's ceiling is 155).
LIMITS_DEG: tuple[tuple[float, float], ...] = (
    (-170.0, 170.0),
    (-170.0, 170.0),
    (-150.0, 150.0),
    (-170.0, 170.0),
    (-170.0, 170.0),
    (-170.0, 170.0),
)
# Slow operations of the fake robot (enable, power on) run 20 times faster; nothing measured here
# depends on them.
FAST = FakeRobotConfig(time_scale=20.0)
CLIENT = "tab-a"
JOG_FRACTION = 0.25  # the speed fraction at server start
J1_JOG_DEG_S = 4.5  # 0.25 x the 18 deg/s cap (J1's lever arm allows the whole cap, motion.md 9.2)


def guard_window_deg(v_lim_deg_s: float) -> float:
    """motion.md 8.2 with the provisional values."""
    return min(GUARD_CEILING_DEG, GUARD_MARGIN_DEG + GUARD_LAG_S * v_lim_deg_s)


def parse_servoj(text: str) -> Joints:
    """The six target angles of one `ServoJ(...)` text as received (protocol.md 5)."""
    inner = text[text.index("(") + 1 : text.rindex(")")]
    numbers = [part.strip() for part in inner.split(",")][:6]
    values = tuple(float(n.split("=")[-1]) for n in numbers)
    assert len(values) == 6, text
    return values  # type: ignore[return-value]


def ms(delta_ns: int) -> float:
    return delta_ns / 1e6


@dataclass
class Heartbeats:
    """A thread that sends `motion_heartbeat` for one motion every `interval_s` until stopped.

    Paced by sleeping to absolute `perf_counter` deadlines (CLAUDE.md conventions).
    """

    rig: MotionRig
    motion_id: str
    interval_s: float = 0.05
    last_effective_ns: int = 0
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None

    def start(self) -> Heartbeats:
        self.last_effective_ns = time.perf_counter_ns()
        self._thread = threading.Thread(
            target=self._run, name=f"test-heartbeat-{self.motion_id}", daemon=True
        )
        self._thread.start()
        return self

    def _run(self) -> None:
        deadline = time.perf_counter()
        while not self._stop.is_set():
            deadline += self.interval_s
            delay = deadline - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            if self._stop.is_set():
                return
            effective_ns = time.perf_counter_ns()
            self.rig.submit(
                CommandKind.MOTION_HEARTBEAT, motion_id=self.motion_id, effective_ns=effective_ns
            )
            self.last_effective_ns = effective_ns

    def stop(self) -> int:
        """Stop sending; returns the effective time of the last heartbeat that was sent."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(2.0)
            assert not self._thread.is_alive()
        return self.last_effective_ns


class MotionRig:
    """A `RobotCore` on a fake robot, with the helpers the motion fault tests share."""

    def __init__(self, rig: CoreRig, robot_id: str) -> None:
        self.rig = rig
        self.core = rig.core
        self.fake = rig.fake
        self.events = rig.events
        self.robot_id = robot_id
        self.heartbeats: list[Heartbeats] = []

    # -- commands -------------------------------------------------------------------------------

    def submit(self, kind: CommandKind, client_id: str | None = CLIENT, **params: Any) -> Any:
        return self.core.submit(Command(self.robot_id, kind, params, "operator", client_id))

    def jog(
        self,
        joint: int = 1,
        direction: int = 1,
        *,
        motion_id: str | None = None,
        heartbeats: bool = True,
    ) -> tuple[str, CommandResult]:
        """Submit `jog_start` (effective now, not late); with `heartbeats`, keep it alive."""
        motion_id = motion_id or f"m-{secrets.token_hex(6)}"
        result: CommandResult = self.submit(
            CommandKind.JOG_START,
            motion_id=motion_id,
            joint=joint,
            direction=direction,
            effective_ns=time.perf_counter_ns(),
            late=False,
        )
        if heartbeats and result.accepted:
            self.heartbeats.append(Heartbeats(self, motion_id).start())
        return motion_id, result

    def plan_step(
        self, axis: str = "x", direction: int = 1, step: float = 10.0, frame: str = "base"
    ) -> str:
        """Plan a Cartesian step and wait until it is ready; returns the plan id."""
        plan_id = secrets.token_urlsafe(24)
        result = self.submit(
            CommandKind.PLAN_STEP,
            plan_id=plan_id,
            frame=frame,
            axis=axis,
            direction=direction,
            step=step,
            client_id=CLIENT,
        )
        assert result.accepted, result
        wait_until(
            lambda: (self.core.plan(plan_id) or {}).get("status") in ("ready", "refused"),
            10.0,
            "the plan to be ready",
        )
        plan = self.core.plan(plan_id)
        assert plan is not None
        assert plan["status"] == "ready", plan
        return plan_id

    def run_plan(self, plan_id: str, motion_id: str | None = None) -> tuple[str, CommandResult]:
        motion_id = motion_id or f"s-{secrets.token_hex(6)}"
        result: CommandResult = self.submit(
            CommandKind.RUN_PLAN,
            motion_id=motion_id,
            plan_id=plan_id,
            effective_ns=time.perf_counter_ns(),
            late=False,
            plan_ok=True,
        )
        return motion_id, result

    def release(self, motion_id: str, reason: str = "released") -> CommandResult:
        result: CommandResult = self.submit(
            CommandKind.MOTION_STOP, motion_id=motion_id, reason=reason
        )
        return result

    def stop(self) -> CommandResult:
        result: CommandResult = self.submit(CommandKind.STOP, reason="test")
        return result

    def stop_heartbeats(self) -> int:
        """Stop every heartbeat thread; returns the newest effective time sent (0 if none)."""
        newest = 0
        for beats in self.heartbeats:
            newest = max(newest, beats.stop())
        self.heartbeats.clear()
        return newest

    def set_speed(self, fraction: float) -> None:
        result = self.submit(CommandKind.SET_SPEED, fraction=fraction)
        assert result.accepted, result

    # -- observation of the product -------------------------------------------------------------

    def snap(self) -> RobotSnapshot:
        return self.core.snapshot()

    def all_events(self) -> list[Event]:
        events, _ = self.events.since(0, limit=5000)
        return list(events)

    def events_of(self, kind: str, after_ns: int = 0) -> list[Event]:
        return [e for e in self.all_events() if e.kind == kind and e.t_ns >= after_ns]

    def motion_event(self, motion_id: str, what: str) -> Event | None:
        for event in self.events_of("motion"):
            if event.data.get("motion_id") == motion_id and event.data.get("what") == what:
                return event
        return None

    def wait_motion_end(self, motion_id: str, timeout_s: float = 6.0) -> Event:
        wait_until(
            lambda: self.motion_event(motion_id, "ended") is not None,
            timeout_s,
            f"motion {motion_id} to end",
        )
        event = self.motion_event(motion_id, "ended")
        assert event is not None
        return event

    def record(self, motion_id: str, timeout_s: float = 3.0) -> Mapping[str, Any]:
        """The motion record of `motion_id` (motion.md 18), from the diagnostics view."""

        def find() -> Mapping[str, Any] | None:
            for row in self.core.diagnostics_view().motion_records:
                if row.get("motion_id") == motion_id:
                    return row
            return None

        wait_until(lambda: find() is not None, timeout_s, f"the record of {motion_id}")
        row = find()
        assert row is not None
        return row

    def stop_events(self, after_ns: int = 0) -> list[Event]:
        return self.events_of("stop", after_ns)

    def stop_event(self, what: str, after_ns: int = 0, phase: str | None = None) -> Event | None:
        for event in self.stop_events(after_ns):
            if event.data.get("what") == what and (phase is None or event.data["phase"] == phase):
                return event
        return None

    def wait_stop_event(
        self, what: str, after_ns: int = 0, phase: str | None = None, timeout_s: float = 8.0
    ) -> Event:
        wait_until(
            lambda: self.stop_event(what, after_ns, phase) is not None,
            timeout_s,
            f"the stop event {what} {phase or ''}",
        )
        event = self.stop_event(what, after_ns, phase)
        assert event is not None
        return event

    def link_down_event(self, port: str, after_ns: int) -> Event | None:
        for event in self.events_of("link", after_ns):
            if event.data.get("port") == port and event.data.get("state") in ("down", "off"):
                return event
        return None

    def state_events(self, after_ns: int = 0) -> list[Event]:
        return self.events_of("state", after_ns)

    # -- what the fake robot received and did ---------------------------------------------------

    def servojs(self, after_ns: int = 0) -> list[ReceivedCommand]:
        return [
            r
            for r in self.fake.received()
            if r.port == "motion" and r.name == "servoj" and r.time_ns > after_ns
        ]

    def dashboard_received(self, after_ns: int = 0) -> list[ReceivedCommand]:
        return [r for r in self.fake.received() if r.port == "dashboard" and r.time_ns > after_ns]

    def dashboard_named(
        self, name: str, after_ns: int = 0, before_ns: int | None = None
    ) -> list[ReceivedCommand]:
        """The dashboard commands called `name` (lower case) the fake robot received."""
        return [
            r
            for r in self.dashboard_received(after_ns)
            if r.name == name and (before_ns is None or r.time_ns <= before_ns)
        ]

    def wait_dashboard(self, name: str, after_ns: int, timeout_s: float = 4.0) -> ReceivedCommand:
        """The first dashboard command `name` received after `after_ns`, once it has arrived."""
        wait_until(
            lambda: bool(self.dashboard_named(name, after_ns)),
            timeout_s,
            f"{name} on the dashboard port",
        )
        return self.dashboard_named(name, after_ns)[0]

    def assert_reset_at_latch(self, latched: Event) -> ReceivedCommand:
        """Rulings 74 and 76: the fault latch `latched` began at the reset rung, and one
        `ResetRobot()` reached the fake robot within one supervisor cycle of it. The event is
        published just after the latch and the reset is sent by another thread, so either may be
        first by a little."""
        assert latched.data["what"] == "latched", latched.data
        assert latched.data["phase"] == "reset_robot", (
            f"ruling 74: a fault latch starts at the reset rung, not {latched.data['phase']!r}"
        )
        reset = self.wait_dashboard("resetrobot", latched.t_ns - int(0.5e9), 2.0)
        delay_ms = ms(reset.time_ns - latched.t_ns)
        assert abs(delay_ms) <= RESET_AT_LATCH_S * 1000, (
            f"ResetRobot() arrived {delay_ms:.1f} ms after the fault latch "
            f"(bound {RESET_AT_LATCH_S * 1000:.0f} ms, ruling 74)"
        )
        return reset

    def assert_no_servoj_after(self, reset: ReceivedCommand) -> None:
        """Ruling 74: the reset clears the controller's target, so no `ServoJ` may reach the
        robot after it (one that does gives the arm a target again, which it goes on to as soon
        as it can move). Checked once the sequence has had time to end, not straight away."""
        late = self.servojs(reset.time_ns)
        assert not late, (
            f"{len(late)} ServoJ reached the robot after ResetRobot(), the first "
            f"{ms(late[0].time_ns - reset.time_ns):.2f} ms after it: {late[0].text} "
            "(ruling 74: the controller holds a target again)"
        )

    def assert_one_reset(self, after_ns: int) -> None:
        """`ResetRobot()` arrived exactly once after `after_ns` (never twice, ruling 76)."""
        resets = self.dashboard_named("resetrobot", after_ns)
        assert len(resets) == 1, [ms(r.time_ns - after_ns) for r in resets]

    def wait_servoj(self, count: int = 1, after_ns: int = 0, timeout_s: float = 3.0) -> None:
        wait_until(
            lambda: len(self.servojs(after_ns)) >= count, timeout_s, f"{count} ServoJ received"
        )

    def joints(self) -> Joints:
        return self.fake.snapshot().joints_deg

    def wait_fake_moving(self, joint: int = 1, min_deg_s: float = 0.5) -> None:
        """Precondition from the fake robot's side: the joint really moves and ServoJ arrive."""

        def moving() -> bool:
            snap = self.fake.snapshot()
            recent = snap.last_servoj_ns is not None and (
                time.perf_counter_ns() - snap.last_servoj_ns < 2 * TICK_S * 1e9
            )
            return recent and abs(snap.joint_speeds_deg_s[joint - 1]) >= min_deg_s

        wait_until(moving, 3.0, f"J{joint} moving under ServoJ on the fake robot")

    def wait_fake_at_rest(self, timeout_s: float = 3.0, still_s: float = 0.2) -> Joints:
        """Wait until no joint of the fake arm has moved by more than 1e-6 deg for `still_s`."""
        deadline = time.perf_counter() + timeout_s
        last = self.joints()
        since = time.perf_counter()
        while True:
            time.sleep(0.005)
            now_joints = self.joints()
            now = time.perf_counter()
            if max(abs(a - b) for a, b in zip(now_joints, last, strict=True)) > 1e-6:
                last, since = now_joints, now
            elif now - since >= still_s:
                return now_joints
            if now > deadline:
                raise AssertionError(f"the fake arm is still moving: {now_joints}")

    def assert_quiet(self, seconds: float) -> None:
        """No `ServoJ` arrives during `seconds` (the fake robot's own counter)."""
        before = self.fake.snapshot().servoj_total
        time.sleep(seconds)
        after = self.fake.snapshot().servoj_total
        assert after == before, f"{after - before} ServoJ arrived after the motion was over"

    # -- states and recovery --------------------------------------------------------------------

    def wait_state(self, state: RobotState, timeout_s: float = 6.0) -> None:
        wait_until(lambda: self.snap().state is state, timeout_s, f"state {state.value}")

    def wait_motion_link_up(self, timeout_s: float = 5.0) -> None:
        wait_until(
            lambda: self.snap().motion_link.state is LinkState.UP, timeout_s, "motion link up"
        )

    def wait_core_at_rest(self, timeout_s: float = 6.0) -> None:
        wait_until(lambda: self.snap().control.at_rest, timeout_s, "the core reports at rest")

    def wait_no_operation(self, timeout_s: float = 8.0) -> None:
        wait_until(lambda: self.snap().control.operation is None, timeout_s, "no operation")

    def operation(self, kind: CommandKind, **params: Any) -> None:
        """Submit a Phase 2 command that starts an operation and wait for it to end."""
        result = self.submit(kind, **params)
        assert result.accepted, (kind, result)
        self.wait_no_operation()

    def enable(self) -> None:
        """Enable through the ordinary command; wait for ENABLED_IDLE and the motion link."""
        self.wait_core_at_rest()
        self.operation(CommandKind.ENABLE, confirmation_ok=True)
        self.wait_state(RobotState.ENABLED_IDLE)
        self.wait_motion_link_up()

    def clear_stop(self) -> None:
        wait_until(
            lambda: self.snap().control.stop.phase is StopPhase.AT_REST,
            8.0,
            "the stop sequence at rest",
        )
        self.operation(CommandKind.CLEAR_STOP)
        wait_until(lambda: not self.snap().control.stop.latched, 3.0, "latch cleared")

    def recover(self) -> None:
        """What the operator does after a fault: Clear Stop, Clear Errors, acknowledge, power on
        and Enable, each only where the state calls for it (core.md 7.3)."""
        wait_until(
            lambda: self.snap().state not in (RobotState.DISCONNECTED, RobotState.STREAMING),
            8.0,
            "links up and no stream",
        )
        if self.snap().control.stop.latched:
            self.clear_stop()
        if self.snap().state is RobotState.ERROR:
            self.operation(CommandKind.CLEAR_ERROR)
            wait_until(lambda: self.snap().state is not RobotState.ERROR, 5.0, "error cleared")
        if self.snap().control.external_latched:
            result = self.submit(CommandKind.ACKNOWLEDGE_EXTERNAL)
            assert result.accepted, result
        if self.snap().state is RobotState.POWERED_OFF:
            self.operation(CommandKind.POWER_ON)
            self.wait_state(RobotState.DISABLED)
        if not self.snap().control.session_enabled:
            self.enable()
        self.wait_state(RobotState.ENABLED_IDLE)
        self.wait_motion_link_up()

    def jog_works(self, joint: int = 2, hold_s: float = 0.2) -> None:
        """The next motion: a short jog moves the fake arm and ends `released` with no fault."""
        before = self.joints()[joint - 1]
        after_ns = time.perf_counter_ns()
        motion_id, result = self.jog(joint, 1)
        assert result.accepted, result
        self.wait_servoj(3, after_ns)
        time.sleep(hold_s)
        self.release(motion_id)
        self.stop_heartbeats()
        end = self.wait_motion_end(motion_id)
        assert end.data["end_reason"] == "released", end.data
        assert self.record(motion_id)["fault"] is None
        moved = self.joints()[joint - 1] - before
        assert moved > 0.1, f"J{joint} moved {moved} deg"
        assert not self.snap().control.stop.latched


def build(
    core_factory: CoreFactory,
    *,
    robot_id: str = "r0",
    limits: Sequence[Sequence[float]] | None = LIMITS_DEG,
    fake_config: FakeRobotConfig = FAST,
    robot_extra: Mapping[str, Any] | None = None,
    **kwargs: Any,
) -> MotionRig:
    """A core on a new fake robot with joint limits configured (unless `limits` is None)."""
    extra: dict[str, Any] = dict(robot_extra or {})
    if limits is not None:
        extra["joint_limits_deg"] = [list(pair) for pair in limits]
    rig = core_factory(robot_id=robot_id, fake_config=fake_config, robot_extra=extra, **kwargs)
    wait_until(lambda: rig.core.snapshot().state is not RobotState.DISCONNECTED, 6.0, "links up")
    return MotionRig(rig, robot_id)


def enabled_rig(core_factory: CoreFactory, **kwargs: Any) -> MotionRig:
    rig = build(core_factory, **kwargs)
    rig.enable()
    return rig


def reserved_stop_rig(core_factory: CoreFactory, **kwargs: Any) -> tuple[MotionRig, int]:
    """An enabled rig with the reserved Stop connection up; returns it and that connection's id
    on the fake robot (the one polled with `RobotMode()`, not `GetErrorID()`)."""
    extra = dict(kwargs.pop("robot_extra", None) or {})
    extra["reserve_stop_connection"] = True
    rig = enabled_rig(core_factory, robot_extra=extra, **kwargs)
    wait_until(
        lambda: rig.fake.snapshot().connections_open["dashboard"] >= 2,
        6.0,
        "the reserved Stop connection",
    )

    def reserved() -> int | None:
        main = {r.connection_id for r in rig.dashboard_named("geterrorid")}
        polled = {r.connection_id for r in rig.dashboard_named("robotmode")} - main
        return min(polled) if polled else None

    wait_until(lambda: reserved() is not None, 4.0, "a poll on the reserved connection")
    conn = reserved()
    assert conn is not None
    return rig, conn


def reject_one(rig: MotionRig) -> None:
    """The controller answers the next ServoJ with an error, and only that one: no error reply
    is left over to be read by the next stream (replies are not paired with requests,
    motion.md 3)."""
    rig.fake.faults.servoj_error_count = 1
    rig.fake.faults.servoj_error_after = 1


@dataclass
class ClearStopTries:
    """Clear Stop submitted again and again until it was accepted (ruling 114(a))."""

    accepted_ns: int  # just before the submit that was accepted
    refused: list[tuple[int, str | None]]  # (just before the submit, the refusal code)

    def codes(self) -> set[str | None]:
        return {code for _, code in self.refused}


def clear_stop_until_accepted(
    rig: MotionRig,
    timeout_s: float,
    *,
    while_refused: Callable[[int], None] | None = None,
) -> ClearStopTries:
    """Submit Clear Stop every 10 ms until it is accepted; `while_refused(n)` is called after the
    n-th refusal (to undo a fault part-way). Fails after `timeout_s`."""
    deadline = time.perf_counter() + timeout_s
    refused: list[tuple[int, str | None]] = []
    while True:
        assert time.perf_counter() < deadline, f"Clear Stop never accepted: {refused[-3:]}"
        before_ns = time.perf_counter_ns()
        result = rig.submit(CommandKind.CLEAR_STOP)
        if result.accepted:
            return ClearStopTries(before_ns, refused)
        refused.append((before_ns, result.code))
        if while_refused is not None:
            while_refused(len(refused))
        time.sleep(0.01)


def stays(predicate: Callable[[], bool], seconds: float, what: str) -> None:
    """`predicate` holds at every check for `seconds` (for things that must NOT happen)."""
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        assert predicate(), what
        time.sleep(0.005)
