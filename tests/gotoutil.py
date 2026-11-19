"""Helpers for the go-to tests of M6 (section 8.1): saved points and go-to plans through the core.

Everything uses public interfaces only: `RobotCore.submit`, `snapshot`, `plan`,
`diagnostics_view`, the event bus and the fake robot's public API. A point is taught as the
operator does it: the arm is put somewhere (the fake's `set_joints`, while the arm is disabled, so
that no motion of the enabled arm is ever made from outside), `save_point` is submitted, and its
capture is what the web layer would store and later pass to `plan_goto` with the point's id and
revision (`core.md` 7.4: the core never reads the points file).

Written from `docs/tasks/M6-phase4-points-gripper.md` 4 and 8.1, `motion.md` 6, 13, 14, 18 and
19, and `core.md` 7.3; nothing here reads a private attribute of the product.
"""

from __future__ import annotations

import itertools
import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from backend.core.drivers import CommandResult
from backend.core.state_machine import CommandKind, RobotState
from backend.sim.kinematics import ArmModel, EulerConvention, Pose, euler_to_matrix
from tests.conftest import CoreRig
from tests.motionutil import (
    START,
    Heartbeats,
    Sample,
    Sampler,
    enable_and_link,
    motion_rig,
    new_id,
    record_of,
    release,
    set_speed,
    wait_idle,
    wait_motion_over,
)
from tests.phase2 import command, snap
from tests.planutil import model
from tests.support import wait_until

Joints = tuple[float, float, float, float, float, float]
Pose6 = tuple[float, float, float, float, float, float]

KINEMATICS = frozenset({"positivesolution", "inversesolution"})
# The six fields of a `PointCapture` (M6 section 4), in the order of the dataclass.
CAPTURE_FIELDS = ("joints_deg", "pose", "user_index", "tool_index", "user_frame", "tool_frame")
# Ruling 94 (a): every motion record carries these, the payload being `mass_kg` and `center_mm`.
ORIGIN_FIELDS = (
    "host",
    "simulated",
    "server_instance_id",
    "joint_speed_cap_deg_s",
    "tool_reach_mm",
    "payload",
)


@dataclass(frozen=True)
class Point:
    """A saved point as the web layer passes it to `plan_goto`: id, revision and capture."""

    point_id: str
    revision: int
    capture: Mapping[str, Any]

    @property
    def joints(self) -> Joints:
        return tuple(self.capture["joints_deg"])  # type: ignore[return-value]

    @property
    def pose(self) -> Pose6:
        return tuple(self.capture["pose"])  # type: ignore[return-value]

    def with_capture(self, **changes: Any) -> Point:
        """The same point with some capture fields replaced (a stored record edited by hand)."""
        capture = dict(self.capture)
        capture.update(changes)
        return Point(self.point_id, self.revision, capture)


# -- points ----------------------------------------------------------------------------------------


def save_point(rig: CoreRig, *, robot_id: str = "r0") -> CommandResult:
    return rig.core.submit(command(CommandKind.SAVE_POINT, robot_id))


def wait_view_at(rig: CoreRig, joints: Sequence[float], timeout_s: float = 5.0) -> None:
    """The core's newest view shows the arm at `joints` (exactly) and at rest."""

    def there() -> bool:
        s = snap(rig)
        packet = s.feedback.packet if s.feedback is not None else None
        return (
            packet is not None
            and tuple(packet.q_actual_deg) == tuple(float(v) for v in joints)
            and s.control.at_rest
        )

    wait_until(there, timeout_s, f"the core's view at {list(joints)} and at rest")


def place(rig: CoreRig, joints: Sequence[float]) -> None:
    """Put the (disabled) fake arm at `joints` and wait until the core sees it there at rest."""
    assert snap(rig).control.session_enabled is False, "the arm is placed only while disabled"
    rig.fake.set_joints(tuple(joints))
    wait_view_at(rig, tuple(rig.fake.snapshot().joints_deg))


def teach(rig: CoreRig, joints: Sequence[float] | None = None, *, robot_id: str = "r0") -> Point:
    """Place the arm (if `joints` is given), `save_point`, and return the point as revision 1."""
    if joints is not None:
        place(rig, joints)
    else:
        wait_view_at(rig, tuple(rig.fake.snapshot().joints_deg))
    result = save_point(rig, robot_id=robot_id)
    assert result.accepted, result.code
    assert result.data is not None
    return Point(new_id(), 1, dict(result.data))


def taught(
    core_factory: Any,
    *positions: Sequence[float],
    fraction: float = 1.0,
    start: Sequence[float] = START,
    robot_id: str = "r0",
    before: Callable[[CoreRig], None] | None = None,
    **kwargs: Any,
) -> tuple[CoreRig, list[Point]]:
    """A core (`motion_rig` with `kwargs`) whose arm was taught `positions` in order, then put at
    `start`, enabled, its motion link up and the speed fraction set. `before(rig)` runs first
    (frames to define and select, say)."""
    rig = motion_rig(core_factory, enable=False, robot_id=robot_id, **kwargs)
    if before is not None:
        before(rig)
    points = [teach(rig, q, robot_id=robot_id) for q in positions]
    place(rig, start)
    enable_and_link(rig)
    set_speed(rig, fraction, robot_id=robot_id)
    return rig, points


def fk_pose(joints: Sequence[float], *, tool: Pose6 | None = None) -> Pose6:
    """The fake robot's own forward kinematics (its URDF model) in user frame 0."""
    pose = model().fk(tuple(joints), tool=Pose(*(tool or (0.0,) * 6)))
    return pose.as_tuple()  # type: ignore[no-any-return]


def ik_joints(pose: Sequence[float], seed: Sequence[float]) -> Joints:
    """The fake robot's inverse kinematics near `seed` (user and tool frame 0)."""
    arm: ArmModel = model()
    return tuple(arm.ik(Pose(*pose), tuple(seed)))  # type: ignore[return-value]


def shifted(joints: Sequence[float], offset_mm: Sequence[float]) -> Joints:
    """The joints that put the flange `offset_mm` (x, y, z in the base) from where `joints` put
    it, with the same orientation (the fake's own kinematics, so the fake reports that pose)."""
    pose = list(fk_pose(joints))
    for k in range(3):
        pose[k] += offset_mm[k]
    return ik_joints(pose, joints)


# -- plans -----------------------------------------------------------------------------------------


def plan_goto(
    rig: CoreRig,
    point: Point,
    path: str,
    *,
    plan_id: str | None = None,
    client_id: str = "client-1",
    robot_id: str = "r0",
) -> CommandResult:
    """Submit `plan_goto` with the point's fields, as the web layer does (M6 section 8.1)."""
    return rig.core.submit(
        command(
            CommandKind.PLAN_GOTO,
            robot_id,
            client_id=client_id,
            plan_id=plan_id or new_id(),
            path=path,
            point_id=point.point_id,
            point_revision=point.revision,
            point=dict(point.capture),
        )
    )


def finished_plan(rig: CoreRig, plan_id: str, timeout_s: float = 20.0) -> dict[str, Any]:
    """Wait until the plan is `ready`, `refused` or `void`; its API form (from its last `plan`
    event if a session reset made the core forget it)."""
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        plan = rig.core.plan(plan_id)
        if plan is not None and plan["status"] in ("ready", "refused", "void"):
            return dict(plan)
        last = plan_events(rig, plan_id)
        if last and last[-1]["status"] in ("ready", "refused", "void"):
            return dict(last[-1])
        time.sleep(0.01)
    raise AssertionError(f"plan {plan_id} never finished planning")


def make_goto(
    rig: CoreRig,
    point: Point,
    path: str,
    *,
    client_id: str = "client-1",
    robot_id: str = "r0",
) -> dict[str, Any]:
    """`plan_goto`, accepted, then the finished plan."""
    plan_id = new_id()
    result = plan_goto(rig, point, path, plan_id=plan_id, client_id=client_id, robot_id=robot_id)
    assert result.accepted, result.code
    assert result.data is not None
    assert result.data["plan_id"] == plan_id
    return finished_plan(rig, plan_id)


def ready_goto(rig: CoreRig, point: Point, path: str, *, robot_id: str = "r0") -> dict[str, Any]:
    plan = make_goto(rig, point, path, robot_id=robot_id)
    assert plan["status"] == "ready", plan["refusal"]
    return plan


def plan_diagnostics(rig: CoreRig, plan_id: str) -> dict[str, Any]:
    """The plan's row in the diagnostics (`plans.jsonl`: point id and revision, the tool)."""
    rows = [dict(r) for r in rig.core.diagnostics_view().plans if r.get("plan_id") == plan_id]
    assert len(rows) == 1, rows
    return rows[0]


def release_page(rig: CoreRig, motion_id: str, why: str, *, robot_id: str = "r0") -> CommandResult:
    """`motion_stop` as the page sends it: `released`, with the page's reason (ruling 99)."""
    return rig.core.submit(
        command(
            CommandKind.MOTION_STOP,
            robot_id,
            motion_id=motion_id,
            reason="released",
            release_reason=why,
        )
    )


def plan_events(rig: CoreRig, plan_id: str) -> list[dict[str, Any]]:
    events, _ = rig.events.since(0, limit=5000)
    return [
        e.data["plan"] for e in events if e.kind == "plan" and e.data["plan"]["plan_id"] == plan_id
    ]


def run_plan(
    rig: CoreRig,
    plan_id: str,
    *,
    motion_id: str | None = None,
    client_id: str = "client-1",
    robot_id: str = "r0",
) -> tuple[CommandResult, str]:
    """`run_plan` as the session layer submits it for a plan token it has redeemed."""
    motion_id = motion_id or new_id()
    result = rig.core.submit(
        command(
            CommandKind.RUN_PLAN,
            robot_id,
            client_id=client_id,
            motion_id=motion_id,
            plan_id=plan_id,
            effective_ns=time.perf_counter_ns(),
            late=False,
            plan_ok=True,
        )
    )
    return result, motion_id


# -- running a go-to -------------------------------------------------------------------------------


@dataclass
class GotoRun:
    """What one go-to did, as the fake robot measured it and as the product reported it."""

    plan: dict[str, Any]
    motion_id: str
    end: dict[str, Any]  # the `ended` motion event's data
    record: dict[str, Any]
    samples: list[Sample]
    servoj_texts: list[str] = field(default_factory=list)
    servoj_times_ns: list[int] = field(default_factory=list)

    @property
    def end_reason(self) -> str:
        return str(self.end["end_reason"])

    @property
    def start_joints(self) -> Joints:
        return self.samples[0].joints

    @property
    def end_joints(self) -> Joints:
        return self.samples[-1].joints


def run_goto(
    rig: CoreRig,
    plan: Mapping[str, Any],
    *,
    release_after_s: float | None = None,
    robot_id: str = "r0",
    timeout_s: float = 20.0,
) -> GotoRun:
    """Run a ready go-to plan with heartbeats every 100 ms (the button held) until it ends by
    itself, or release it after `release_after_s`; wait until the arm is idle and at rest."""
    rig.fake.clear_received()
    sampler = Sampler(rig).start()
    time.sleep(0.03)
    result, motion_id = run_plan(rig, plan["plan_id"], robot_id=robot_id)
    assert result.accepted, result.code
    beats = Heartbeats(rig, motion_id, robot_id=robot_id).start()
    try:
        if release_after_s is not None:
            deadline = time.perf_counter() + release_after_s
            while time.perf_counter() < deadline and snap(rig).control.motion is not None:
                time.sleep(0.005)
            release(rig, motion_id, robot_id=robot_id)
        end = wait_motion_over(rig, motion_id, timeout_s)
    finally:
        beats.stop()
    if snap(rig).control.stop.latched:  # a fault: the caller's assertions say which
        wait_until(lambda: snap(rig).control.at_rest, timeout_s, "at rest after the fault")
    else:
        wait_idle(rig, timeout_s)
    time.sleep(0.1)
    samples = sampler.stop()
    sent = [r for r in rig.fake.received() if r.port == "motion" and r.name == "servoj"]
    return GotoRun(
        plan=dict(plan),
        motion_id=motion_id,
        end=dict(end.data),
        record=record_of(rig, motion_id),
        samples=samples,
        servoj_texts=[r.text for r in sent],
        servoj_times_ns=[r.time_ns for r in sent],
    )


# -- what the fake robot received ------------------------------------------------------------------


def servoj_count(rig: CoreRig) -> int:
    return int(rig.fake.snapshot().servoj_total)


def kinematics_calls(rig: CoreRig) -> list[str]:
    return [r.name for r in rig.fake.received() if r.name in KINEMATICS]


def dashboard_names(rig: CoreRig) -> set[str]:
    return {r.name for r in rig.fake.received() if r.port == "dashboard"}


def fake_still(rig: CoreRig, still_s: float = 0.1, timeout_s: float = 3.0) -> Joints:
    """Wait until no joint of the fake arm has changed by more than 1e-6 deg for `still_s` (the
    follower's last creep toward its target included); returns the joints."""
    deadline = time.perf_counter() + timeout_s
    last = rig.fake.snapshot().joints_deg
    since = time.perf_counter()
    while True:
        time.sleep(0.005)
        now = rig.fake.snapshot().joints_deg
        if largest_joint_difference(now, last) > 1e-6:
            last, since = now, time.perf_counter()
        elif time.perf_counter() - since >= still_s:
            return now  # type: ignore[no-any-return]
        assert time.perf_counter() < deadline, f"the fake arm is still moving: {now}"


def nothing_moves(rig: CoreRig, servoj_before: int, joints_before: Sequence[float]) -> None:
    """For a refusal: no `ServoJ` reached the fake robot and its arm is where it was (take
    `joints_before` from `fake_still`)."""
    time.sleep(0.15)
    assert servoj_count(rig) == servoj_before, "a ServoJ reached the robot"
    moved = max(
        abs(a - b) for a, b in zip(rig.fake.snapshot().joints_deg, joints_before, strict=True)
    )
    assert moved == 0.0, f"the arm moved {moved} deg"
    assert snap(rig).control.motion is None


# -- the invariants of motion.md 19 on what the fake robot received ------------------------------

TICK_S = 0.030
START_TOL_DEG = 0.1
STEP_BOUND_FACTOR = 1.05
GUARD_MARGIN_DEG = 2.0
GUARD_LAG_S = 0.30
GUARD_CEILING_DEG = 10.0
WIRE_DEG = 1e-6  # a ServoJ carries six decimals


def servoj_targets(texts: Sequence[str]) -> list[Joints]:
    out: list[Joints] = []
    for text in texts:
        assert text.startswith("ServoJ("), text
        assert text.endswith(")"), text
        parts = text[len("ServoJ(") : -1].split(",")
        out.append(tuple(float(p) for p in parts[:6]))  # type: ignore[arg-type]
    return out


def arm_at(samples: Sequence[Sample], t_s: float) -> Joints:
    """The fake arm's joints at `t_s`, from the sampler's polls (linear between two polls)."""
    if t_s <= samples[0].t_s:
        return samples[0].joints
    for a, b in itertools.pairwise(samples):
        if a.t_s <= t_s <= b.t_s:
            k = 0.0 if b.t_s == a.t_s else (t_s - a.t_s) / (b.t_s - a.t_s)
            return tuple(x + k * (y - x) for x, y in zip(a.joints, b.joints, strict=True))  # type: ignore[return-value]
    return samples[-1].joints


def stream_problems(
    run: GotoRun,
    *,
    cap_deg_s: float,
    soft_limits: Sequence[tuple[float, float]],
) -> list[str]:
    """The invariants of `motion.md` 19 that can be judged on the fake robot's record of a go-to:

    - I10 (rulings 91, 104(a), 112(a)): no step between consecutive `ServoJ` targets above
      `step_bound = cap * TICK_PERIOD_S * 1.05`; the first target at most `START_TOL_DEG` plus
      `step_bound` from the arm where the stream began;
    - I1: every target within the guard window `min(10, 2 + 0.3 * v_lim[j])` of the fake arm at
      the moment the target arrived (the core's newest view is at most one packet older, so a
      joint's travel in 20 ms is allowed on top);
    - I2: every target inside the soft range, or no further outside than the previous one.
    """
    problems: list[str] = []
    targets = servoj_targets(run.servoj_texts)
    if not targets:
        return ["no ServoJ arrived"]
    bound = cap_deg_s * TICK_S * STEP_BOUND_FACTOR
    v_lim = run.record["v_lim_deg_s"]
    windows = [min(GUARD_CEILING_DEG, GUARD_MARGIN_DEG + GUARD_LAG_S * v) for v in v_lim]
    previous: Sequence[float] = run.start_joints
    for i, target in enumerate(targets):
        limit = bound + (START_TOL_DEG if i == 0 else 0.0)
        arm = arm_at(run.samples, run.servoj_times_ns[i] / 1e9)
        for j in range(6):
            step = abs(target[j] - previous[j])
            if step > limit + WIRE_DEG:
                problems.append(f"I10: ServoJ {i}, J{j + 1} stepped {step:.6f} > {limit:.6f}")
            if abs(target[j] - arm[j]) > windows[j] + v_lim[j] * 0.020 + WIRE_DEG:
                problems.append(
                    f"I1: ServoJ {i}, J{j + 1} is {abs(target[j] - arm[j]):.4f} deg from the arm "
                    f"(window {windows[j]:.4f})"
                )
            lo, hi = soft_limits[j]
            vy = max(0.0, lo - target[j], target[j] - hi)
            vx = max(0.0, lo - previous[j], previous[j] - hi)
            if vy > WIRE_DEG and vy > vx + WIRE_DEG:
                problems.append(f"I2: ServoJ {i}, J{j + 1} violation {vy:.6f} after {vx:.6f}")
        previous = target
    return problems


def soft_range(limits: Sequence[Sequence[float]], margin_deg: float) -> list[tuple[float, float]]:
    return [(float(lo) + margin_deg, float(hi) - margin_deg) for lo, hi in limits]


# -- geometry --------------------------------------------------------------------------------------


def rotation_deg(a: Sequence[float], b: Sequence[float]) -> float:
    """The angle between two orientations given as the fake's `xyz_fixed` angle triples."""
    ra = euler_to_matrix(a[3], a[4], a[5], EulerConvention.XYZ_FIXED)
    rb = euler_to_matrix(b[3], b[4], b[5], EulerConvention.XYZ_FIXED)
    c = (float(np.trace(ra.T @ rb)) - 1.0) / 2.0
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def distance_to_segment_mm(p: Sequence[float], a: Sequence[float], b: Sequence[float]) -> float:
    pv, av, bv = np.array(p[:3]), np.array(a[:3]), np.array(b[:3])
    ab = bv - av
    length2 = float(ab @ ab)
    t = 0.0 if length2 == 0.0 else min(1.0, max(0.0, float((pv - av) @ ab) / length2))
    return float(np.linalg.norm(pv - (av + t * ab)))


def largest_joint_difference(a: Sequence[float], b: Sequence[float]) -> float:
    return max(abs(x - y) for x, y in zip(a, b, strict=True))


def wait_enabled_idle(rig: CoreRig, timeout_s: float = 8.0) -> None:
    wait_until(lambda: snap(rig).state is RobotState.ENABLED_IDLE, timeout_s, "enabled_idle")
