"""A scripted rig for ``MotionLoop``: an injected clock, a recording sink, a scripted host, a
first-order arm, and a checker for the invariants I1 to I7 of motion.md 19 (M5 sections 6, 10.2).

Everything runs on the test thread, one ``MotionLoop.tick`` at a time; nothing opens a socket.
The arm model is the follower of M5 section 9.1 without its alarms: per joint
``position += (target - position) * (1 - exp(-dt / tau))`` with ``tau = 0.1 s`` by default.

Written from the specification only (``motion.md`` 4 to 11, 19; ``M5-phase3-motion.md`` 6).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from backend.control.loop import LoopSample, MotionLoop, MotionRequest
from backend.control.path import JointPath, PathLimits, path_limits, path_metrics
from backend.control.planner import PlannedPath
from backend.control.profile import PathProfile, ProfileState
from backend.control.ticker import Tick
from backend.robot.wire import Reply
from backend.safety.gate import GateInputs
from backend.safety.guard import Thresholds, guard_window_deg
from backend.safety.limits import JointLimits

Joints = tuple[float, float, float, float, float, float]

PERIOD_NS = 30_000_000
PERIOD_S = 0.030
MS = 1_000_000
T0_NS = 10_000_000_000  # an arbitrary origin of the scripted clock
TOL = 1e-9
# ServoJ carries six decimals (protocol.md 5): a target on a bound may be printed up to 5e-7 deg
# beyond it, so the checker compares what the wire says with this tolerance.
WIRE_TOL = 6e-7

LIMITS = JointLimits(lower_deg=(-170.0,) * 6, upper_deg=(170.0,) * 6, margin_deg=2.0)
JOG_CAPS: Joints = (14.9, 14.9, 18.0, 18.0, 18.0, 18.0)
HOME: Joints = (0.0, 10.0, 20.0, -30.0, 40.0, -50.0)

GOOD_GATE = GateInputs(
    links_up=True,
    session_ok=True,
    robot_type_ok=True,
    enable_status=1,
    error_status=0,
    robot_mode=7,
    run_queued_cmd=1,
    motion_link_up=True,
    stop_latched=False,
    fresh=True,
)

# Each hard row of motion.md 7 (R1 to R7) as a change to the good gate inputs.
HARD_FAILURES: dict[str, dict[str, Any]] = {
    "session_links": {"links_up": False},
    "session_reset": {"session_ok": False},
    "wrong_robot": {"robot_type_ok": False},
    "not_enabled": {"enable_status": 0},
    "alarm_status": {"error_status": 1},
    "alarm_mode": {"robot_mode": 9},
    "mode": {"robot_mode": 3},
    "queue_stopped": {"run_queued_cmd": 0},
    "motion_link": {"motion_link_up": False},
}

_SERVOJ = re.compile(
    r"^ServoJ\(([^,()]+),([^,()]+),([^,()]+),([^,()]+),([^,()]+),([^,()]+),"
    r"t=0\.100,lookahead_time=50\.0,gain=500\.0\)$"
)


def parse_servoj(command: str) -> Joints:
    """The six joints of a ``ServoJ`` with the fixed parameters of motion.md 4 (step 7)."""
    match = _SERVOJ.match(command)
    assert match is not None, f"not a ServoJ of motion.md 4: {command!r}"
    return tuple(float(x) for x in match.groups())  # type: ignore[return-value]


class Clock:
    """The scripted ``clock_ns``; counts its reads."""

    def __init__(self, start_ns: int = T0_NS) -> None:
        self.now_ns = start_ns
        self.reads = 0

    def __call__(self) -> int:
        self.reads += 1
        return self.now_ns


class SinkFault(Exception):
    """Raised by a sink scripted to fail with something that is not a robot error."""


class RecordingSink:
    """A ``ServoSink`` that records every command and can be scripted to fail."""

    def __init__(self) -> None:
        self.connected = True
        self.sent: list[tuple[int, str]] = []  # (rig tick number, command)
        self.drains = 0
        self.tick_no = -1
        self.raise_on_send: BaseException | None = None
        self.raise_on_drain: BaseException | None = None
        self.replies: list[Reply] = []
        self.sends_after_close = 0

    @property
    def is_connected(self) -> bool:
        return self.connected

    def send(self, command: str) -> None:
        if not self.connected:
            self.sends_after_close += 1
        if self.raise_on_send is not None:
            exc, self.raise_on_send = self.raise_on_send, None
            raise exc
        self.sent.append((self.tick_no, command))

    def drain(self) -> tuple[Reply, ...]:
        self.drains += 1
        if self.raise_on_drain is not None:
            exc, self.raise_on_drain = self.raise_on_drain, None
            raise exc
        out, self.replies = tuple(self.replies), []
        return out


@dataclass
class Arm:
    """A first-order follower of the last target sent (M5 section 9.1, without alarms)."""

    q: list[float]
    tau_s: float = 0.1
    target: Joints | None = None
    frozen: bool = False  # follower_frozen: accepts targets and does not move
    drift_deg_s: Joints = (0.0,) * 6  # added motion, independent of the target

    def advance(self, dt_s: float) -> None:
        if dt_s <= 0:
            return
        if self.target is not None and not self.frozen:
            k = 1.0 - math.exp(-dt_s / self.tau_s)
            for j in range(6):
                self.q[j] += (self.target[j] - self.q[j]) * k
        for j in range(6):
            self.q[j] += self.drift_deg_s[j] * dt_s


@dataclass
class TickLog:
    """What happened on one rig tick."""

    no: int
    now_ns: int
    sample: LoopSample | None
    sent: list[Joints]
    statuses: list[tuple[str | None, str | None]]


@dataclass
class ScriptedHost:
    """A ``LoopHost`` reading the rig's arm; records statuses, faults and motion records."""

    rig: Rig
    statuses: list[tuple[int, str | None, str | None]] = field(default_factory=list)
    records: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    faults: list[tuple[int, str, dict[str, Any]]] = field(default_factory=list)
    sample_calls: int = 0

    def sample(self) -> LoopSample | None:
        self.sample_calls += 1
        if self.rig.sample_raises is not None:
            raise self.rig.sample_raises
        return None if self.rig.sample_missing else self.rig.current_sample

    def stream_status(self, motion_id: str | None, status: str | None) -> None:
        self.statuses.append((self.rig.tick_no, motion_id, status))

    def motion_ended(self, record: Mapping[str, Any]) -> None:
        self.records.append((self.rig.tick_no, dict(record)))

    def fault(self, cause: str, detail: Mapping[str, Any]) -> None:
        self.faults.append((self.rig.tick_no, cause, dict(detail)))


class Rig:
    """Drives one ``MotionLoop`` tick by tick.

    ``step()`` advances the clock (by one period unless told otherwise), lets the arm follow its
    last target over that time, builds the newest sample from the arm (a new packet every tick
    unless frozen) and calls ``tick`` once. ``gate`` and ``fresh`` script the sample's gate
    inputs; ``sample_missing`` makes ``sample()`` return ``None``.
    """

    def __init__(
        self,
        *,
        q0: Sequence[float] = HOME,
        limits: JointLimits = LIMITS,
        thresholds: Thresholds | None = None,
        heartbeat_timeout_ms: float = 300.0,
        settle_timeout_s: float = 1.0,
        profile_factory: Callable[[float, PathLimits], PathProfile] | None = None,
        tau_s: float = 0.1,
    ) -> None:
        self.clock = Clock()
        self.sink = RecordingSink()
        self.host = ScriptedHost(self)
        self.arm = Arm(q=list(q0), tau_s=tau_s)
        self.limits = limits
        self.thresholds = thresholds or Thresholds()
        self.tick_no = -1
        self.index = 0
        self.seq = 100
        self.timestamp_ms = 5_000_000
        self.gate = GOOD_GATE
        self.sample_missing = False
        self.sample_raises: BaseException | None = None
        self.measured_offset: list[float] = [0.0] * 6  # added to the arm in the sample only
        self.packet_frozen = False  # the same packet again (no new feedback)
        self.tool_xyz: Callable[[Rig], tuple[float, float, float]] = lambda _r: (300.0, 0.0, 400.0)
        self.timestamp_step_ms: int | None = None  # None: follows the clock
        self.current_sample: LoopSample | None = None
        self.log: list[TickLog] = []
        kwargs: dict[str, Any] = {
            "limits": limits,
            "thresholds": self.thresholds,
            "heartbeat_timeout_ms": heartbeat_timeout_ms,
            "settle_timeout_s": settle_timeout_s,
            "clock_ns": self.clock,
        }
        if profile_factory is not None:
            kwargs["profile_factory"] = profile_factory
        self.loop = MotionLoop(self.sink, self.host, **kwargs)

    # -- scripting -------------------------------------------------------------------------------

    def jog(
        self,
        joint: int = 0,
        direction: int = 1,
        *,
        motion_id: str = "m1",
        fraction: float = 0.25,
        caps: Joints = JOG_CAPS,
        tool_cap: float = 250.0,
        age_ms: float = 0.0,
        hold: bool = True,
    ) -> MotionRequest:
        """Put a jog in the mailbox, sent ``age_ms`` before the present time."""
        request = MotionRequest(
            motion_id=motion_id,
            kind="joint_jog",
            owner_client_id="client-a",
            hold=hold,
            effective_ns=self.clock.now_ns - int(age_ms * MS),
            speed_fraction=fraction,
            joint_caps_deg_s=caps,
            tool_cap_mm_s=tool_cap,
            jog=(joint, direction),
            planned=None,
        )
        self.loop.start(request)
        return request

    def plan(
        self,
        path: JointPath,
        *,
        motion_id: str = "p1",
        kind: str = "cartesian_step",
        hold: bool = False,
        fraction: float = 0.25,
        cap: float = 18.0,
        tool_cap: float = 250.0,
        tool_travel: Sequence[float] | None = None,
        age_ms: float = 0.0,
    ) -> MotionRequest:
        """Put a planned motion along ``path`` in the mailbox."""
        planned = planned_path(path, tool_travel=tool_travel, kind=kind, hold=hold)
        request = MotionRequest(
            motion_id=motion_id,
            kind=kind,  # type: ignore[arg-type]
            owner_client_id="client-a",
            hold=hold,
            effective_ns=self.clock.now_ns - int(age_ms * MS),
            speed_fraction=fraction,
            joint_caps_deg_s=(cap,) * 6,
            tool_cap_mm_s=tool_cap,
            jog=None,
            planned=planned,
        )
        self.loop.start(request)
        return request

    def heartbeat(self, motion_id: str = "m1", *, age_ms: float = 0.0) -> None:
        self.loop.heartbeat(motion_id, self.clock.now_ns - int(age_ms * MS))

    def set_gate(self, **changes: Any) -> None:
        self.gate = replace(GOOD_GATE, **changes)

    # -- driving ---------------------------------------------------------------------------------

    def step(self, *, dt_ns: int = PERIOD_NS, skipped: int = 0, late_ns: int = 0) -> TickLog:
        """One rig tick: time passes, the arm follows, the newest sample is built, ``tick`` runs.

        ``dt_ns`` is the time since the previous tick; ``skipped`` the deadlines the ticker
        skipped; ``late_ns`` how long after its due time this tick woke.
        """
        self.tick_no += 1
        self.sink.tick_no = self.tick_no
        self.clock.now_ns += dt_ns
        self.arm.advance(dt_ns / 1e9)
        if not self.packet_frozen or self.current_sample is None:
            self.seq += 1
            if self.timestamp_step_ms is None:
                self.timestamp_ms += round(dt_ns / MS)
            else:
                self.timestamp_ms += self.timestamp_step_ms
            self.current_sample = LoopSample(
                packet_seq=self.seq,
                t_rx_ns=self.clock.now_ns - 2 * MS,
                timestamp_ms=self.timestamp_ms,
                q_actual_deg=tuple(
                    q + o for q, o in zip(self.arm.q, self.measured_offset, strict=True)
                ),  # type: ignore[arg-type]
                tool_xyz_mm=self.tool_xyz(self),
                tcp_speed_reported=(0.0,) * 6,
                gate=self.gate,
            )
        elif self.current_sample.gate != self.gate:
            self.current_sample = replace(self.current_sample, gate=self.gate)
        sample = None if self.sample_missing else self.current_sample
        before = len(self.sink.sent)
        status_before = len(self.host.statuses)
        self.index += 1 + skipped
        due = self.clock.now_ns - late_ns
        self.loop.tick(
            Tick(index=self.index, due_ns=due, woke_ns=self.clock.now_ns, skipped=skipped)
        )
        sent = [parse_servoj(c) for _, c in self.sink.sent[before:]]
        assert len(sent) <= 1, f"more than one ServoJ on one tick: {sent}"
        if sent:
            self.arm.target = sent[-1]
        entry = TickLog(
            no=self.tick_no,
            now_ns=self.clock.now_ns,
            sample=sample,
            sent=sent,
            statuses=[(m, s) for _, m, s in self.host.statuses[status_before:]],
        )
        self.log.append(entry)
        return entry

    def run(self, ticks: int, *, heartbeat: str | None = None) -> list[TickLog]:
        out = []
        for _ in range(ticks):
            if heartbeat is not None:
                self.heartbeat(heartbeat)
            out.append(self.step())
        return out

    def run_until_ended(
        self, *, limit: int = 5000, heartbeat: str | None = None, motion: int = 1
    ) -> list[TickLog]:
        """Tick until ``motion`` motion records have arrived (and the stream is idle)."""
        out = []
        for _ in range(limit):
            if heartbeat is not None:
                self.heartbeat(heartbeat)
            out.append(self.step())
            if len(self.host.records) >= motion:
                return out
        raise AssertionError(f"the motion did not end within {limit} ticks")

    # -- reading ---------------------------------------------------------------------------------

    @property
    def sends(self) -> list[tuple[int, Joints]]:
        return [(no, parse_servoj(c)) for no, c in self.sink.sent]

    @property
    def targets(self) -> list[Joints]:
        return [q for _, q in self.sends]

    @property
    def record(self) -> dict[str, Any]:
        assert len(self.host.records) == 1, self.host.records
        return self.host.records[0][1]

    @property
    def fault_causes(self) -> list[str]:
        return [cause for _, cause, _ in self.host.faults]

    def last_status(self) -> str | None:
        return self.host.statuses[-1][2] if self.host.statuses else None


def planned_path(
    path: JointPath,
    *,
    tool_travel: Sequence[float] | None = None,
    kind: str = "cartesian_step",
    hold: bool = False,
) -> PlannedPath:
    """A ``PlannedPath`` for ``path`` as the planner would return it (metrics of motion.md 5.2)."""
    travel = tuple(tool_travel) if tool_travel is not None else (0.0,) * (len(path.samples) - 1)
    metrics = path_metrics(path, tool_travel_mm=travel)
    joint_travel = tuple(
        sum(abs(b[j] - a[j]) for a, b in zip(path.samples, path.samples[1:], strict=False))
        for j in range(6)
    )
    return PlannedPath(
        kind=kind,  # type: ignore[arg-type]
        run_mode="hold" if hold else "click",
        path=path,
        metrics=metrics,
        start_joints_deg=path.samples[0],
        end_pose=(300.0, 0.0, 400.0, 180.0, 0.0, 0.0),
        user_index=0,
        tool_index=0,
        tool_travel_mm=sum(travel),
        joint_travel_deg=joint_travel,  # type: ignore[arg-type]
        used_convention=None,
        kinematics_calls=0,
        call_ms_median=0.0,
    )


def line_path(start: Sequence[float], delta: Sequence[float], segments: int) -> JointPath:
    """``segments + 1`` evenly spaced samples from ``start`` to ``start + delta``."""
    samples = tuple(
        tuple(start[j] + delta[j] * i / segments for j in range(6)) for i in range(segments + 1)
    )
    return JointPath(samples=samples)  # type: ignore[arg-type]


def jog_limits(
    joint: int,
    direction: int,
    measured: Sequence[float],
    *,
    fraction: float,
    caps: Joints = JOG_CAPS,
) -> tuple[JointPath, PathLimits]:
    """The path and limits a jog must have (motion.md 6, 5.3 with the tool term skipped)."""
    goal = list(measured)
    goal[joint] = LIMITS.soft_upper(joint) if direction > 0 else LIMITS.soft_lower(joint)
    path = JointPath(samples=(tuple(measured), tuple(goal)))  # type: ignore[arg-type]
    pl = path_limits(
        path_metrics(path, tool_travel_mm=(0.0,)),
        speed_fraction=fraction,
        joint_caps_deg_s=caps,
        tool_cap_mm_s=None,
        factor=1.0,
    )
    return path, pl


# -- profiles for the guard tests ------------------------------------------------------------------


class JumpingProfile:
    """A generator fault (M5 6, criterion 6): on tick ``at`` it jumps to the far end of the path."""

    def __init__(self, length: float, limits: PathLimits, *, at: int = 3) -> None:
        self.inner = PathProfile(length, limits)
        self.length = length
        self.at = at
        self.count = 0
        self.jumped = False

    def step(self) -> ProfileState:
        self.count += 1
        state = self.inner.step()
        if self.count >= self.at and not self.inner.stopping:
            self.jumped = True
            return ProfileState(s=self.length, v=0.0, a=0.0, finished=False)
        return state

    def begin_stop(self) -> None:
        self.inner.begin_stop()

    def freeze(self) -> None:
        self.inner.freeze()

    @property
    def stopping(self) -> bool:
        return self.inner.stopping

    @property
    def error(self) -> str | None:
        return self.inner.error


class ScriptedProfile:
    """An adversarial generator: ``s`` taken from a script, whatever it is (NaN, backwards...)."""

    def __init__(self, length: float, limits: PathLimits, script: Sequence[float]) -> None:  # noqa: ARG002
        self.length = length
        self.script = list(script)
        self.i = 0
        self._stopping = False
        self.frozen = False
        self.last = 0.0

    def step(self) -> ProfileState:
        if self.frozen or self.i >= len(self.script):
            return ProfileState(s=self.last, v=0.0, a=0.0, finished=True)
        s = self.script[self.i]
        self.i += 1
        self.last = s
        return ProfileState(s=s, v=1.0, a=0.0, finished=False)

    def begin_stop(self) -> None:
        self._stopping = True

    def freeze(self) -> None:
        self.frozen = True

    @property
    def stopping(self) -> bool:
        return self._stopping

    @property
    def error(self) -> str | None:
        return None


# -- the invariant checker -------------------------------------------------------------------------


@dataclass
class StreamFacts:
    """What the checker needs to know about one stream to judge it."""

    first_tick: int
    window: Joints  # guard_window_deg of the motion's v_lim
    v_lim: Joints
    hold: bool
    stop_v_s: float | None = None


def window_for(pl: PathLimits, thresholds: Thresholds | None = None) -> Joints:
    return guard_window_deg(pl.v_lim_deg_s, thresholds or Thresholds())


def check_invariants(
    log: Sequence[TickLog],
    *,
    limits: JointLimits,
    windows: Mapping[int, Joints],
    hard_ticks: set[int] | None = None,
    abort_tick: int | None = None,
    stream_starts: Sequence[int] = (),
    last_fresh: Mapping[int, Joints] | None = None,
    heartbeat_deadline_ns: Mapping[int, int] | None = None,
    start_tol_deg: float = 0.1,
) -> list[str]:
    """Return every violation of I1, I2, I4, I5 and I7 in ``log`` (empty when none).

    ``windows[tick]`` is the guard window that applies on that tick (a missing entry means the
    tick is outside every stream, so a send there violates I4). ``hard_ticks``: ticks whose gate
    failed hard; every tick from the first of them on must be silent until a new stream starts
    (``stream_starts``). ``abort_tick``: nothing may be sent from that tick on.
    ``last_fresh[tick]`` overrides the measured position the guard must use (stale feedback).
    ``heartbeat_deadline_ns[tick]``: the newest effective heartbeat time plus the timeout plus
    one period; a RUNNING status that is still in force after it violates I7.
    """
    problems: list[str] = []
    previous: list[float] | None = None
    silent_from: int | None = None
    starts = set(stream_starts)
    for entry in log:
        if entry.no in starts:
            previous = None
            silent_from = None
        if hard_ticks and entry.no in hard_ticks and silent_from is None:
            silent_from = entry.no
        if not entry.sent:
            continue
        target = entry.sent[-1]
        if abort_tick is not None and entry.no >= abort_tick:
            problems.append(f"I4: sent on tick {entry.no}, after the abort at {abort_tick}")
        if silent_from is not None:
            problems.append(
                f"I4: sent on tick {entry.no}, after a hard gate failure at {silent_from}"
            )
        window = windows.get(entry.no)
        if window is None:
            problems.append(f"I4: sent on tick {entry.no} with no stream")
            continue
        if entry.sample is None:
            problems.append(f"I1: sent on tick {entry.no} with no sample")
            continue
        measured = (
            last_fresh[entry.no]
            if last_fresh is not None and entry.no in last_fresh
            else entry.sample.q_actual_deg
        )
        if entry.no in starts:
            for j in range(6):
                if not abs(target[j] - measured[j]) <= start_tol_deg + WIRE_TOL:
                    problems.append(
                        f"I5: first target of the stream at tick {entry.no}, joint {j + 1}: "
                        f"{target[j]} vs measured {measured[j]}"
                    )
        reference: Sequence[float] = measured if previous is None else previous
        for j in range(6):
            w = min(window[j], 10.0)
            if not math.isfinite(target[j]) or abs(target[j] - measured[j]) > w + WIRE_TOL:
                problems.append(
                    f"I1: tick {entry.no}, joint {j + 1}: {target[j]} is "
                    f"{abs(target[j] - measured[j])} from {measured[j]} (window {w})"
                )
            vy = limits.violation(j, target[j])
            vx = limits.violation(j, reference[j])
            if not (vy <= WIRE_TOL or vy <= vx + WIRE_TOL):
                problems.append(
                    f"I2: tick {entry.no}, joint {j + 1}: violation {vy} after {vx} "
                    f"({reference[j]} -> {target[j]})"
                )
        previous = list(target)
    if heartbeat_deadline_ns:
        status: str | None = None
        for entry in log:
            for _, s in entry.statuses:
                status = s
            deadline = heartbeat_deadline_ns.get(entry.no)
            if status == "running" and deadline is not None and entry.now_ns > deadline:
                problems.append(f"I7: still running on tick {entry.no}, past its heartbeat bound")
    return problems


def make_reply(error_id: int, echo: str = "ServoJ()") -> Reply:
    frame = f"{error_id},{{}},{echo}"
    return Reply(error_id=error_id, body="", echo=echo, frame=frame)
