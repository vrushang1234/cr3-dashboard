"""Helpers for the Phase 3 tests that run real motions through the core against the fake robot.

Everything uses public interfaces only: `RobotCore.submit`, `RobotCore.snapshot`, the event bus
and the fake robot's public API. Written from `docs/tasks/M5-phase3-motion.md` 7.1 and
`docs/architecture/motion.md`; nothing here reads a private attribute of the product.
"""

from __future__ import annotations

import math
import threading
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from backend.core.capabilities import ALL_CAPABILITIES
from backend.core.drivers import CommandResult
from backend.core.events import Event
from backend.core.registry import DeviceRegistry
from backend.core.state_machine import CommandKind, RobotState
from backend.sim import FakeRobotConfig
from tests.conftest import CoreFactory, CoreRig
from tests.coreutil import config_document, make_config, robot_entry
from tests.phase2 import command, snap, submit, to_enabled, wait_for_state
from tests.support import wait_until

Joints = tuple[float, float, float, float, float, float]

START: Joints = (106.075073, 2.879166, 68.326088, 16.651398, -96.545937, 78.707039)
# The configured soft limits used where a test does not care (wide, inside the model's ceilings).
WIDE_LIMITS: tuple[tuple[float, float], ...] = (
    (-150.0, 150.0),
    (-80.0, 80.0),
    (-140.0, 140.0),
    (-150.0, 150.0),
    (-150.0, 150.0),
    (-150.0, 150.0),
)
MARGIN_DEG = 3.0  # `joint_limit_margin_deg` default: a jog stops this far inside a limit
JOG_CAP_DEG_S = 18.0  # `limits.joint_speed_cap_deg_s` default
TOOL_CAP_MM_S = 250.0
POLL_S = 0.004


def limits_for(
    joint: int, direction: int, travel_deg: float, start: Joints = START
) -> list[list[float]]:
    """Limits that leave `travel_deg` of room for a jog of `joint` (1-based) in `direction`."""
    limits = [list(pair) for pair in WIDE_LIMITS]
    edge = start[joint - 1] + direction * (MARGIN_DEG + travel_deg)
    limits[joint - 1][1 if direction > 0 else 0] = edge
    return limits


def fake_config(
    limits: Sequence[Sequence[float]] = WIDE_LIMITS, **overrides: Any
) -> FakeRobotConfig:
    """A fast fake robot whose follower soft limits are the configured ones."""
    values: dict[str, Any] = {
        "time_scale": 20.0,
        "joint_limits_deg": tuple((float(lo), float(hi)) for lo, hi in limits),
    }
    values.update(overrides)
    return FakeRobotConfig(**values)


def motion_rig(
    core_factory: CoreFactory,
    *,
    limits: Sequence[Sequence[float]] | None = WIDE_LIMITS,
    robot_id: str = "r0",
    fake_overrides: dict[str, Any] | None = None,
    robot_extra: dict[str, Any] | None = None,
    document_extra: dict[str, Any] | None = None,
    enable: bool = True,
    **factory: Any,
) -> CoreRig:
    """A core on a fake robot with joint limits configured, enabled and with its motion link up."""
    extra: dict[str, Any] = dict(robot_extra or {})
    if limits is not None:
        extra["joint_limits_deg"] = [list(pair) for pair in limits]
    rig = core_factory(
        robot_id=robot_id,
        fake_config=fake_config(
            limits if limits is not None else WIDE_LIMITS, **(fake_overrides or {})
        ),
        robot_extra=extra,
        document_extra=document_extra,
        **factory,
    )
    if enable:
        enable_and_link(rig)
    return rig


def enable_and_link(rig: CoreRig) -> None:
    to_enabled(rig)
    wait_until(lambda: snap(rig).motion_link.state.value == "up", 5.0, "motion link up")


def new_id() -> str:
    return uuid.uuid4().hex


def motion_events(rig: CoreRig, motion_id: str | None = None) -> list[Event]:
    events, _ = rig.events.since(0, limit=5000)
    return [
        e
        for e in events
        if e.kind == "motion" and (motion_id is None or e.data.get("motion_id") == motion_id)
    ]


def ended_event(rig: CoreRig, motion_id: str) -> Event:
    ended = [e for e in motion_events(rig, motion_id) if e.data["what"] == "ended"]
    assert len(ended) == 1, f"{len(ended)} ended events for {motion_id}"
    return ended[0]


def wait_motion_over(rig: CoreRig, motion_id: str, timeout_s: float = 8.0) -> Event:
    """Wait for the `ended` event of the motion; returns it."""
    wait_until(
        lambda: any(e.data["what"] == "ended" for e in motion_events(rig, motion_id)),
        timeout_s,
        f"motion {motion_id} to end",
    )
    return ended_event(rig, motion_id)


def wait_idle(rig: CoreRig, timeout_s: float = 8.0) -> None:
    """No motion, the arm at rest and the state back to ENABLED_IDLE."""
    wait_until(
        lambda: snap(rig).control.motion is None and snap(rig).control.at_rest,
        timeout_s,
        "no motion and at rest",
    )
    wait_for_state(rig, RobotState.ENABLED_IDLE, timeout_s)


def jog_command(
    rig: CoreRig,
    joint: int,
    direction: int,
    motion_id: str,
    *,
    robot_id: str = "r0",
    client_id: str = "client-1",
    effective_ns: int | None = None,
) -> CommandResult:
    return rig.core.submit(
        command(
            CommandKind.JOG_START,
            robot_id,
            client_id=client_id,
            motion_id=motion_id,
            joint=joint,
            direction=direction,
            effective_ns=time.perf_counter_ns() if effective_ns is None else effective_ns,
            late=False,
        )
    )


def heartbeat(
    rig: CoreRig, motion_id: str, *, robot_id: str = "r0", at_ns: int | None = None
) -> Any:
    return rig.core.submit(
        command(
            CommandKind.MOTION_HEARTBEAT,
            robot_id,
            motion_id=motion_id,
            effective_ns=time.perf_counter_ns() if at_ns is None else at_ns,
        )
    )


def release(rig: CoreRig, motion_id: str, *, robot_id: str = "r0", reason: str = "released") -> Any:
    return rig.core.submit(
        command(CommandKind.MOTION_STOP, robot_id, motion_id=motion_id, reason=reason)
    )


def set_speed(rig: CoreRig, fraction: float, robot_id: str = "r0") -> None:
    result = submit(rig, CommandKind.SET_SPEED, robot_id, fraction=fraction)
    assert result.accepted, result.code


class Heartbeats:
    """A thread that sends a heartbeat for a motion every 100 ms until stopped."""

    def __init__(self, rig: CoreRig, motion_id: str, *, robot_id: str = "r0") -> None:
        self._rig = rig
        self._motion_id = motion_id
        self._robot_id = robot_id
        self._stop = threading.Event()
        self.sent_ns: list[int] = []
        self._thread = threading.Thread(target=self._run, name="test-heartbeats", daemon=True)

    def start(self) -> Heartbeats:
        self._thread.start()
        return self

    def _run(self) -> None:
        next_s = time.perf_counter()
        while not self._stop.is_set():
            now_ns = time.perf_counter_ns()
            self.sent_ns.append(now_ns)
            heartbeat(self._rig, self._motion_id, robot_id=self._robot_id, at_ns=now_ns)
            next_s += 0.1
            while not self._stop.is_set() and time.perf_counter() < next_s:
                time.sleep(0.005)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(2.0)


@dataclass
class Sample:
    t_s: float
    joints: Joints
    speeds: Joints
    pose: Joints = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)


class Sampler:
    """Polls the fake robot's true state every few milliseconds (its view, not the product's)."""

    def __init__(self, rig_or_fake: Any) -> None:
        self._fake = rig_or_fake.fake if hasattr(rig_or_fake, "fake") else rig_or_fake
        self.samples: list[Sample] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="test-sampler", daemon=True)

    def start(self) -> Sampler:
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.is_set():
            s = self._fake.snapshot()
            self.samples.append(
                Sample(time.perf_counter(), s.joints_deg, s.joint_speeds_deg_s, s.tool_pose)
            )
            time.sleep(POLL_S)

    def stop(self) -> list[Sample]:
        self._stop.set()
        self._thread.join(2.0)
        return self.samples


@dataclass
class JogRun:
    """What one jog did, as measured on the fake robot and reported by the product."""

    motion_id: str
    joint: int
    direction: int
    result: CommandResult
    samples: list[Sample]
    t_start_s: float
    t_release_s: float | None
    end_reason: str | None
    record: dict[str, Any] | None = None
    servoj_texts: list[str] = field(default_factory=list)
    servoj_times_ns: list[int] = field(default_factory=list)

    @property
    def start_joints(self) -> Joints:
        return self.samples[0].joints

    @property
    def end_joints(self) -> Joints:
        return self.samples[-1].joints


def windowed_speeds(samples: Sequence[Sample], joint: int, window_s: float) -> list[float]:
    """Signed speed of `joint` (1-based) in deg/s over every window of `window_s` of the samples."""
    out: list[float] = []
    j = 0
    for i, s in enumerate(samples):
        while j < i and samples[i].t_s - samples[j].t_s > window_s:
            j += 1
        dt = samples[i].t_s - samples[j].t_s
        if dt >= 0.8 * window_s:
            out.append((s.joints[joint - 1] - samples[j].joints[joint - 1]) / dt)
    return out


def tool_speeds(samples: Sequence[Sample], window_s: float) -> list[float]:
    """Tool-centre speed in mm/s over every window of `window_s` of the samples."""
    out: list[float] = []
    j = 0
    for i, s in enumerate(samples):
        while j < i and samples[i].t_s - samples[j].t_s > window_s:
            j += 1
        dt = samples[i].t_s - samples[j].t_s
        if dt >= 0.8 * window_s:
            a, b = samples[j].pose, s.pose
            out.append(math.dist(a[:3], b[:3]) / dt)
    return out


def commanded_speeds(
    texts: Sequence[str], times_ns: Sequence[int], joint: int, window_s: float
) -> list[float]:
    """Speed of the `ServoJ` targets of `joint` (1-based) over windows of `window_s`, by the
    fake robot's own receive times: what the dashboard asked for, free of the follower's jitter."""
    pts = [(t / 1e9, parse_servoj(x)[0][joint - 1]) for x, t in zip(texts, times_ns, strict=True)]
    out: list[float] = []
    k = 0
    for i in range(len(pts)):
        while k < len(pts) and pts[k][0] - pts[i][0] < window_s:
            k += 1
        if k >= len(pts):
            break
        out.append(abs(pts[k][1] - pts[i][1]) / (pts[k][0] - pts[i][0]))
    return out


def run_jog(
    rig: CoreRig,
    joint: int,
    direction: int,
    *,
    hold_s: float | None,
    robot_id: str = "r0",
    wait_s: float = 8.0,
) -> JogRun:
    """Jog `joint` for `hold_s` (None: until the motion ends by itself), release, wait for rest."""
    rig.fake.clear_received()
    motion_id = new_id()
    sampler = Sampler(rig).start()
    time.sleep(0.03)
    t0 = time.perf_counter()
    result = jog_command(rig, joint, direction, motion_id, robot_id=robot_id)
    beats = Heartbeats(rig, motion_id, robot_id=robot_id).start() if result.accepted else None
    t_release: float | None = None
    end_reason: str | None = None
    try:
        if result.accepted:
            if hold_s is not None:
                deadline = t0 + hold_s
                while time.perf_counter() < deadline and snap(rig).control.motion is not None:
                    time.sleep(0.005)
                if snap(rig).control.motion is not None:
                    t_release = time.perf_counter()
                    release(rig, motion_id, robot_id=robot_id)
            end = wait_motion_over(rig, motion_id, wait_s)
            end_reason = end.data["end_reason"]
    finally:
        if beats is not None:
            beats.stop()
    if result.accepted:
        wait_idle(rig, wait_s)
        time.sleep(0.05)
    samples = sampler.stop()
    sent = [r for r in rig.fake.received() if r.port == "motion"]
    return JogRun(
        motion_id,
        joint,
        direction,
        result,
        samples,
        t0,
        t_release,
        end_reason,
        None,
        [r.text for r in sent],
        [r.time_ns for r in sent],
    )


def parse_servoj(text: str) -> tuple[Joints, str]:
    """The six angles of a `ServoJ(...)` text, and the rest of its arguments."""
    assert text.startswith("ServoJ("), text
    assert text.endswith(")"), text
    parts = text[len("ServoJ(") : -1].split(",")
    return tuple(float(p) for p in parts[:6]), ",".join(parts[6:])  # type: ignore[return-value]


def servoj_texts(rig: CoreRig) -> list[str]:
    return [r.text for r in rig.fake.received() if r.port == "motion" and r.name == "servoj"]


def record_of(rig: CoreRig, motion_id: str) -> dict[str, Any]:
    """The motion record of `motion_id` from the core's diagnostics (waits a moment for it)."""
    holder: list[dict[str, Any]] = []

    def found() -> bool:
        rows = [dict(r) for r in rig.core.diagnostics_view().motion_records]
        holder[:] = [r for r in rows if r.get("motion_id") == motion_id]
        return bool(holder)

    wait_until(found, 5.0, f"record of {motion_id}")
    return holder[0]


def angle_between_deg(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b, strict=True)))


def motion_registry(
    tmp_path: Any,
    fakes: Sequence[Any],
    *,
    limits: Sequence[Sequence[float]] | None = WIDE_LIMITS,
    robot_extra: dict[str, Any] | None = None,
    document_extra: dict[str, Any] | None = None,
    data_dir: Any = None,
) -> Any:
    """A `DeviceRegistry` over fake robots r0, r1, ... with joint limits set (not started)."""
    extra: dict[str, Any] = dict(robot_extra or {})
    if limits is not None:
        extra["joint_limits_deg"] = [list(pair) for pair in limits]
    entries = [
        robot_entry(
            f"r{i}",
            "127.0.0.1",
            address={
                "dashboard_port": f.dashboard_port,
                "motion_port": f.motion_port,
                "feedback_port": f.feedback_port,
            },
            alarm_refresh_s=0.5,
            **extra,
        )
        for i, f in enumerate(fakes)
    ]
    document = config_document(robots=entries, **(document_extra or {}))
    config = make_config(tmp_path / "cfg", document)
    ids = [f"r{i}" for i in range(len(fakes))]
    return DeviceRegistry(
        config,
        grants=dict.fromkeys(ids, ALL_CAPABILITIES),
        simulated=frozenset(ids),
        data_dir=data_dir if data_dir is not None else tmp_path / "data",
    )
