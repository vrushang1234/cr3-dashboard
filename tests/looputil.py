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

from hypothesis import strategies as st

from backend.control.loop import LoopSample, MotionLoop, MotionRequest
from backend.control.path import JointPath, PathLimits, path_limits, path_metrics
from backend.control.planner import PlannedPath
from backend.control.profile import PathProfile, ProfileState
from backend.control.ticker import Tick
from backend.robot.errors import ConnectionClosed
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


def check_invariants(
    log: Sequence[TickLog],
    *,
    limits: JointLimits,
    windows: Mapping[int, Joints],
    hard_ticks: set[int] | None = None,
    stream_starts: Sequence[int] = (),
    last_fresh: Mapping[int, Joints] | None = None,
    alive_limit_ns: Mapping[int, int] | None = None,
    start_tol_deg: float = 0.1,
) -> list[str]:
    """Return every violation of I1, I2, I4, I5 and I7 in ``log`` (empty when none).

    ``windows[tick]`` is the guard window that applies on that tick (a missing entry means the
    tick is outside every stream, so a send there violates I4). ``hard_ticks``: ticks whose gate
    failed hard or before which an abort was posted; every tick from the first of them on must be
    silent until a new stream starts (``stream_starts``). ``last_fresh[tick]`` overrides the
    measured position the guard must use (stale feedback). ``alive_limit_ns[tick]``: for a held
    motion whose status after that tick is ``running``, its newest effective heartbeat time plus
    the timeout; a tick later than that with the motion still running violates I7 (the stop must
    begin on the first tick past it, so "plus one tick" of I7 holds with room to spare).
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
    if alive_limit_ns:
        for entry in log:
            limit = alive_limit_ns.get(entry.no)
            if limit is not None and entry.now_ns > limit:
                problems.append(
                    f"I7: running on tick {entry.no}, {(entry.now_ns - limit) / 1e6} ms past "
                    "its newest effective heartbeat plus the timeout"
                )
    return problems


def make_reply(error_id: int, echo: str = "ServoJ()") -> Reply:
    frame = f"{error_id},{{}},{echo}"
    return Reply(error_id=error_id, body="", echo=echo, frame=frame)


# -- random scripts (M5 section 10.2) -------------------------------------------------------------


STOP_ACC = 180.0  # STOP_ACC_DEG_S2: the leading joint during a planned stop
STOP_JERK = 1800.0
RUN_ACC = 90.0  # JOINT_ACC_DEG_S2


def stop_bound_deg(v_deg_s: float) -> float:
    """Travel of the leading joint allowed after a stop begins at speed ``v`` (motion.md 5.4).

    ``v/2 * (v/a + a/j)`` for the stop itself, taken at the speed the profile may still reach
    while its acceleration is brought to zero (ruling 38: ``a_run^2 / (2 j)`` more), plus one
    tick of travel and the travel during that acceleration's ramp-down (``a_run / j``).
    """
    v = v_deg_s + RUN_ACC**2 / (2.0 * STOP_JERK)
    return v / 2.0 * (v / STOP_ACC + STOP_ACC / STOP_JERK) + v * (PERIOD_S + RUN_ACC / STOP_JERK)


@dataclass
class StartSpec:
    kind: str  # "jog" or "plan"
    joint: int = 0
    direction: int = 1
    fraction: float = 0.25
    hold: bool = True
    delta: Joints = (0.0,) * 6  # a plan's straight joint path
    segments: int = 4
    age_ms: float = 0.0
    start_error_deg: float = 0.0  # how far the plan's first sample is from the arm


@dataclass
class Event:
    """What happens before one tick of a random script."""

    dt_ms: int = 30
    start: StartSpec | None = None
    heartbeat_age_ms: float | None = None  # a heartbeat for the newest motion
    heartbeat_other: bool = False  # a heartbeat for a motion id that is not active
    end: str | None = None  # "mine", "none" (whatever is active) or "other"
    abort: bool = False
    gate: str = "good"  # "good", a HARD_FAILURES key, "stale", "missing" or "latched"
    offset: tuple[int, float] | None = None  # measured offset of one joint from now on
    move: tuple[int, float] | None = None  # the arm itself moved (by hand) by this much
    error_reply: bool = False
    link: str | None = None  # "lost_send", "lost_drain", "restore"


@dataclass
class Outcome:
    rig: Rig
    windows: dict[int, Joints]
    hard_ticks: set[int]
    stream_starts: list[int]
    last_fresh: dict[int, Joints]
    alive_limit_ns: dict[int, int]
    stream_ticks: dict[str, list[int]]  # motion id -> ticks it was streaming (start .. end)
    leads: dict[str, tuple[int, int]]  # motion id -> (leading joint, its direction on the path)
    requests: dict[str, MotionRequest]


def jog_window(spec: StartSpec, caps: Joints, thresholds: Thresholds) -> Joints:
    v_lim = [0.0] * 6
    v_lim[spec.joint] = spec.fraction * caps[spec.joint]
    return guard_window_deg(tuple(v_lim), thresholds)  # type: ignore[arg-type]


def _post_start(rig: Rig, spec: StartSpec, motion_id: str, caps: Joints, plan_cap: float) -> tuple:
    """Post a start; return the request, its guard window and its leading joint and direction."""
    if spec.kind == "jog":
        request = rig.jog(
            spec.joint,
            spec.direction,
            motion_id=motion_id,
            fraction=spec.fraction,
            caps=caps,
            age_ms=spec.age_ms,
            hold=spec.hold,
        )
        return request, jog_window(spec, caps, rig.thresholds), (spec.joint, spec.direction)
    start = list(rig.arm.q)
    start[0] += spec.start_error_deg
    path = line_path(start, spec.delta, spec.segments)
    request = rig.plan(
        path,
        motion_id=motion_id,
        kind="goto_joint" if spec.hold else "cartesian_step",
        hold=spec.hold,
        fraction=spec.fraction,
        cap=plan_cap,
        age_ms=spec.age_ms,
    )
    window: Joints = (2.0,) * 6
    if max(abs(d) for d in spec.delta) >= 1e-6:
        pl = path_limits(
            path_metrics(path, tool_travel_mm=(0.0,) * spec.segments),
            speed_fraction=spec.fraction,
            joint_caps_deg_s=(plan_cap,) * 6,
            tool_cap_mm_s=250.0,
            factor=0.95,
        )
        window = guard_window_deg(pl.v_lim_deg_s, rig.thresholds)
    lead = max(range(6), key=lambda j: abs(spec.delta[j]))
    return request, window, (lead, 1 if spec.delta[lead] >= 0 else -1)


def _apply_gate(rig: Rig, gate: str, link_up: bool) -> None:
    rig.sample_missing = gate == "missing"
    if gate in HARD_FAILURES:
        changes = dict(HARD_FAILURES[gate])
        changes.setdefault("motion_link_up", link_up)
        rig.set_gate(**changes)
    elif gate == "stale":
        rig.set_gate(fresh=False, motion_link_up=link_up)
    elif gate == "latched":
        rig.set_gate(stop_latched=True, motion_link_up=link_up)
    else:
        rig.set_gate(motion_link_up=link_up)


def run_script(
    events: Sequence[Event],
    *,
    q0: Sequence[float] = HOME,
    limits: JointLimits = LIMITS,
    caps: Joints = JOG_CAPS,
    plan_cap: float = 18.0,
    tail: int = 120,
    profile_factory: Callable[[float, PathLimits], Any] | None = None,
    timeout_ms: float = 300.0,
) -> Outcome:
    """Run ``events`` (then ``tail`` quiet ticks) and collect what the checkers need.

    The motion link, once lost, stays down (gate R7 fails) until an event restores it.
    """
    rig = Rig(q0=q0, limits=limits, profile_factory=profile_factory)
    windows_by_id: dict[str, Joints] = {}
    requests: dict[str, MotionRequest] = {}
    alive: dict[str, int] = {}
    leads: dict[str, tuple[int, int]] = {}
    hard: set[int] = set()
    last_fresh: dict[int, Joints] = {}
    fresh_q: Joints | None = None
    newest: str | None = None
    status_by_id: dict[str, str | None] = {}
    alive_limit: dict[int, int] = {}
    link_up = True
    for event in [*events, *([Event()] * tail)]:
        tick_no = rig.tick_no + 1
        if event.start is not None:
            newest = f"m{len(requests) + 1}"
            request, window, lead = _post_start(rig, event.start, newest, caps, plan_cap)
            requests[newest] = request
            windows_by_id[newest] = window
            leads[newest] = lead
            alive[newest] = request.effective_ns
        if event.heartbeat_age_ms is not None and newest is not None:
            eff = rig.clock.now_ns - int(event.heartbeat_age_ms * MS)
            rig.loop.heartbeat(newest, eff)
            ended = any(str(r.get("motion_id")) == newest for _, r in rig.host.records)
            if status_by_id.get(newest) != "stopping" and not ended:
                # Read at the next tick: it extends the motion if that is still running then.
                alive[newest] = max(alive[newest], eff)
        if event.heartbeat_other:
            rig.loop.heartbeat("not-a-motion", rig.clock.now_ns)
        if event.end == "mine" and newest is not None:
            rig.loop.end(newest, "released")
        elif event.end == "none":
            rig.loop.end(None, "halted")
        elif event.end == "other":
            rig.loop.end("not-a-motion", "released")
        if event.abort:
            rig.loop.abort()
            hard.add(tick_no)
        if event.offset is not None:
            rig.measured_offset[event.offset[0]] = event.offset[1]
        if event.move is not None:
            rig.arm.q[event.move[0]] += event.move[1]
        if event.error_reply:
            rig.sink.replies.append(make_reply(-1))
        lost = event.link in ("lost_send", "lost_drain")
        if lost:
            exc = ConnectionClosed("lost", host="127.0.0.1", port=30003)
            if event.link == "lost_send":
                rig.sink.raise_on_send = exc
            else:
                rig.sink.raise_on_drain = exc
        elif event.link == "restore":
            link_up = True
            rig.sink.connected = True
            rig.sink.raise_on_send = None
            rig.sink.raise_on_drain = None
        _apply_gate(rig, event.gate, link_up)
        if not link_up or event.gate == "missing" or event.gate in HARD_FAILURES:
            hard.add(tick_no)
        entry = rig.step(dt_ns=event.dt_ms * MS, skipped=max(0, round(event.dt_ms / 30) - 1))
        if lost and rig.sink.raise_on_send is None and rig.sink.raise_on_drain is None:
            link_up = False  # the sink raised: the link is gone until restored
            rig.sink.connected = False
        sample = entry.sample
        if sample is not None and sample.gate.fresh:
            fresh_q = sample.q_actual_deg
        elif sample is not None and fresh_q is not None:
            last_fresh[entry.no] = fresh_q
        for motion_id, value in entry.statuses:
            if motion_id is not None:
                status_by_id[motion_id] = value
            else:
                for key in status_by_id:
                    status_by_id[key] = None
        for no, record in rig.host.records:
            if no == entry.no:
                status_by_id[str(record.get("motion_id"))] = None
        for motion_id, value in status_by_id.items():
            if value == "running" and requests[motion_id].hold:
                alive_limit[entry.no] = alive[motion_id] + int(timeout_ms * MS)
    # Streams: from the tick its first status arrived ("running", or "stopping" for one that
    # faulted on its first tick) to the tick of its record.
    stream_ticks: dict[str, list[int]] = {}
    starts: list[int] = []
    ends = {str(r.get("motion_id")): no for no, r in rig.host.records}
    for no, motion_id, value in rig.host.statuses:
        if value is not None and motion_id is not None and motion_id not in stream_ticks:
            stream_ticks[motion_id] = list(range(no, ends.get(motion_id, rig.tick_no) + 1))
            starts.append(no)
    windows = {
        no: windows_by_id[motion_id] for motion_id, ticks in stream_ticks.items() for no in ticks
    }
    return Outcome(
        rig=rig,
        windows=windows,
        hard_ticks=hard,
        stream_starts=starts,
        last_fresh=last_fresh,
        alive_limit_ns=alive_limit,
        stream_ticks=stream_ticks,
        leads=leads,
        requests=requests,
    )


def check_outcome(outcome: Outcome) -> list[str]:
    """I1, I2, I4, I5, I6 and I7 over everything the sink was given."""
    problems = check_invariants(
        outcome.rig.log,
        limits=outcome.rig.limits,
        windows=outcome.windows,
        hard_ticks=outcome.hard_ticks,
        stream_starts=outcome.stream_starts,
        last_fresh=outcome.last_fresh,
        alive_limit_ns=outcome.alive_limit_ns,
    )
    problems += check_stops(outcome.rig, outcome.stream_ticks, outcome.leads, outcome.windows)
    return problems


def guard_moved_target_ticks(rig: Rig, windows: Mapping[int, Joints]) -> set[int]:
    """The ticks on which the guard had to move the target: the measured position of that tick
    lies farther than the guard window from the target sent before it, so no target equal to the
    generator's could have been inside the window.

    A ``guard_violation`` in the host's faults names only some of them: the loop reports the
    FIRST fault of a motion, so a clamp that comes after another fault (the arm displaced during
    the stop that followed a stalled loop, say) is not in that list."""
    ticks: set[int] = set()
    previous: Joints | None = None
    for entry in rig.log:
        window = windows.get(entry.no)
        if previous is not None and window is not None and entry.sample is not None:
            measured = entry.sample.q_actual_deg
            if any(
                abs(p - m) > w + WIRE_TOL
                for p, m, w in zip(previous, measured, window, strict=True)
            ):
                ticks.add(entry.no)
        previous = entry.sent[-1] if entry.sent else None
    return ticks


def check_stops(
    rig: Rig,
    stream_ticks: Mapping[str, Sequence[int]],
    leads: Mapping[str, tuple[int, int]],
    windows: Mapping[int, Joints] | None = None,
) -> list[str]:
    """I6: after a stop begins the leading joint never goes back, travels at most the stop
    distance for its speed at that moment, and the motion never returns to ``running``.

    Judged on the targets sent, which are the generator's own unless the guard changed them; a
    motion in which the guard changed a target is therefore left out: one with a
    ``guard_violation``, and one in which the measured position left the guard window around the
    previous target (``guard_moved_target_ticks``; needs ``windows``)."""
    problems: list[str] = []
    sent = {entry.no: entry.sent[-1] for entry in rig.log if entry.sent}
    clamped = {no for no, cause, _ in rig.host.faults if cause == "guard_violation"}
    if windows is not None:
        clamped |= guard_moved_target_ticks(rig, windows)
    for motion_id, ticks in stream_ticks.items():
        if clamped & set(ticks):
            continue  # the guard changed the targets: they are not the generator's any more
        mine = [(no, s) for no, m, s in rig.host.statuses if m == motion_id]
        stop_at = next((no for no, s in mine if s == "stopping"), None)
        if stop_at is None:
            continue
        if any(s == "running" for no, s in mine if no > stop_at):
            problems.append(f"I6: {motion_id} returned to running after its stop at {stop_at}")
        lead, sign = leads[motion_id]
        before = [sent[no][lead] for no in ticks if no < stop_at and no in sent]
        after = [sent[no][lead] for no in ticks if no >= stop_at and no in sent]
        if not after:
            continue
        v = abs(before[-1] - before[-2]) / PERIOD_S if len(before) >= 2 else 0.0
        if len(before) == 1:
            first = rig.log[ticks[0]].sample
            v = abs(before[0] - first.q_actual_deg[lead]) / PERIOD_S if first else 0.0
        origin = before[-1] if before else after[0]
        previous = origin
        for x in after:
            if (x - previous) * sign < -WIRE_TOL:
                problems.append(f"I6: {motion_id} went back after its stop ({previous} -> {x})")
            previous = x
        travel = max((x - origin) * sign for x in after)
        bound = stop_bound_deg(v)
        if travel > bound + WIRE_TOL:
            problems.append(
                f"I6: {motion_id} travelled {travel} deg after its stop at {v} deg/s "
                f"(bound {bound})"
            )
    return problems


# -- Hypothesis strategies for random scripts -----------------------------------------------------

GATE_CHOICES: tuple[str, ...] = (*sorted(HARD_FAILURES), "stale", "missing", "latched")


@st.composite
def start_specs(draw: st.DrawFn, *, plans: bool = True) -> StartSpec:
    kind = draw(st.sampled_from(["jog", "plan"] if plans else ["jog"]))
    fraction = draw(st.sampled_from([0.05, 0.25, 0.5, 1.0]))
    age_ms = draw(st.sampled_from([0.0, 0.0, 0.0, 40.0, 140.0, 280.0, 320.0]))
    if kind == "jog":
        return StartSpec(
            kind="jog",
            joint=draw(st.integers(0, 5)),
            direction=draw(st.sampled_from([1, -1])),
            fraction=fraction,
            hold=True,
            age_ms=age_ms,
        )
    delta = tuple(draw(st.floats(-15.0, 15.0)) for _ in range(6))
    return StartSpec(
        kind="plan",
        fraction=fraction,
        hold=draw(st.booleans()),
        delta=delta,  # type: ignore[arg-type]
        segments=draw(st.integers(1, 8)),
        age_ms=age_ms,
        start_error_deg=draw(st.sampled_from([0.0, 0.0, 0.0, 0.05, 0.3])),
    )


@st.composite
def scripts(
    draw: st.DrawFn,
    *,
    disruptions: Sequence[str] = (
        "end_mine",
        "end_none",
        "end_other",
        "abort",
        "gate",
        "offset",
        "error_reply",
        "link",
        "stall",
        "jitter",
        "heartbeats_stop",
        "heartbeats_late",
        "heartbeat_other",
    ),
    plans: bool = True,
    max_blocks: int = 5,
) -> list[Event]:
    """Blocks of a few dozen ticks, each with an optional start and one or two disruptions."""
    events: list[Event] = []
    for _ in range(draw(st.integers(1, max_blocks))):
        length = draw(st.integers(1, 50))
        block = [Event() for _ in range(length)]
        if draw(st.integers(0, 4)) > 0:
            block[0].start = draw(start_specs(plans=plans))
        heartbeat_until = length
        late = False
        for _ in range(draw(st.integers(0, 2))):
            what = draw(st.sampled_from(list(disruptions)))
            at = draw(st.integers(0, length - 1))
            if what == "end_mine":
                block[at].end = "mine"
            elif what == "end_none":
                block[at].end = "none"
            elif what == "end_other":
                block[at].end = "other"
            elif what == "abort" and block[at].start is None:
                block[at].abort = True
            elif what == "gate":
                gate = draw(st.sampled_from(GATE_CHOICES))
                for k in range(at, min(length, at + draw(st.integers(1, 40)))):
                    block[k].gate = gate
            elif what == "offset":
                block[at].offset = (
                    draw(st.integers(0, 5)),
                    draw(st.one_of(st.floats(-0.5, 0.5), st.floats(-12.0, 12.0))),
                )
            elif what == "move":
                block[at].move = (draw(st.integers(0, 5)), draw(st.floats(-12.0, 12.0)))
            elif what == "error_reply":
                block[at].error_reply = True
            elif what == "link":
                block[at].link = draw(st.sampled_from(["lost_send", "lost_drain"]))
                block[-1].link = "restore"
            elif what == "stall":
                block[at].dt_ms = draw(st.sampled_from([160, 250, 600]))
            elif what == "jitter":
                for k in range(at, length):
                    block[k].dt_ms = draw(st.sampled_from([12, 30, 30, 45, 61, 90, 140]))
            elif what == "heartbeats_stop":
                heartbeat_until = at
            elif what == "heartbeats_late":
                late = True
            elif what == "heartbeat_other":
                block[at].heartbeat_other = True
        for k in range(heartbeat_until):
            block[k].heartbeat_age_ms = draw(st.floats(150.0, 450.0)) if late else 0.0
        events.extend(block)
    return events
