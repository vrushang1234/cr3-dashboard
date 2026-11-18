"""Helpers for the Cartesian-step tests: plans through the core, and the expected end pose.

Poses are the controller's six numbers (x, y, z in mm; rx, ry, rz in deg, the `xyz_fixed`
convention, which is the fake robot's). The expected end pose of a step is computed here from
`motion.md` 14.3 with rotation matrices; orientations are compared as rotations, never angle by
angle (BOARD.md ruling 39).
"""

from __future__ import annotations

import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import pytest

from backend.core.state_machine import CommandKind
from backend.sim.kinematics import EulerConvention, euler_to_matrix
from tests.conftest import CoreFactory, CoreRig
from tests.motionutil import (
    START,
    Sampler,
    enable_and_link,
    motion_rig,
    new_id,
    record_of,
    wait_idle,
    wait_motion_over,
)
from tests.phase2 import command, snap, submit
from tests.planutil import axis_matrix, rotation_angle_deg
from tests.support import wait_until

CONV = EulerConvention.XYZ_FIXED
Pose6 = tuple[float, float, float, float, float, float]

# Three poses that differ in orientation: with START they make the verifier's three
# discriminating poses (motion.md 15), so tool-frame and rotation steps are allowed.
VERIFY_OFFSETS = (
    (0.0, 0.0, 0.0, 15.0, -10.0, 20.0),
    (0.0, 0.0, 0.0, -15.0, 12.0, -25.0),
    (5.0, 0.0, 0.0, 25.0, 8.0, 30.0),
)


def verified_rig(
    core_factory: CoreFactory,
    *,
    start: Sequence[float] = START,
    **kwargs: Any,
) -> CoreRig:
    """A core whose orientation convention has been verified, the arm back at `start`, enabled."""
    rig = motion_rig(core_factory, enable=False, **kwargs)
    for offset in VERIFY_OFFSETS:
        rig.fake.set_joints(tuple(a + b for a, b in zip(start, offset, strict=True)))
        time.sleep(0.45)
    rig.fake.set_joints(tuple(start))
    wait_until(lambda: orientation_status(rig) == "verified", 5.0, "orientation verified")
    time.sleep(0.4)
    enable_and_link(rig)
    return rig


def orientation_status(rig: CoreRig) -> str:
    health = rig.core.diagnostics_view().motion_health
    assert health is not None
    return str(health["orientation"]["status"])


def make_plan(
    rig: CoreRig,
    *,
    frame: str,
    axis: str,
    direction: int,
    step: float,
    plan_id: str | None = None,
    client_id: str = "client-1",
    robot_id: str = "r0",
    timeout_s: float = 20.0,
) -> dict[str, Any]:
    """Submit `plan_step` and wait until the plan is `ready`, `refused` or `void`; its API form."""
    plan_id = plan_id or new_id()
    result = submit(
        rig,
        CommandKind.PLAN_STEP,
        robot_id,
        plan_id=plan_id,
        frame=frame,
        axis=axis,
        direction=direction,
        step=step,
        client_id=client_id,
    )
    assert result.accepted, result.code
    assert result.data is not None
    assert result.data["plan_id"] == plan_id
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        plan = rig.core.plan(plan_id)
        if plan is not None and plan["status"] in ("ready", "refused", "void"):
            return dict(plan)
        # a session reset (an alarm after a rejected solution) forgets the plan at once: its
        # last `plan` event still says how it ended
        events, _ = rig.events.since(0, limit=5000)
        last = [
            e.data["plan"]
            for e in events
            if e.kind == "plan" and e.data["plan"]["plan_id"] == plan_id
        ]
        if last and last[-1]["status"] in ("ready", "refused", "void"):
            return dict(last[-1])
        time.sleep(0.02)
    raise AssertionError(f"plan {plan_id} never finished planning")


def start_plan(
    rig: CoreRig, plan_id: str, *, motion_id: str | None = None, client_id: str = "client-1"
) -> tuple[Any, str]:
    """`run_plan` as the session layer submits it for a plan whose token it has redeemed."""
    motion_id = motion_id or new_id()
    result = rig.core.submit(
        command(
            CommandKind.RUN_PLAN,
            "r0",
            client_id=client_id,
            motion_id=motion_id,
            plan_id=plan_id,
            effective_ns=time.perf_counter_ns(),
            late=False,
            plan_ok=True,
        )
    )
    return result, motion_id


def pose_matrix(pose: Sequence[float]) -> np.ndarray:
    return euler_to_matrix(pose[3], pose[4], pose[5], CONV)  # type: ignore[no-any-return]


def expected_pose(
    start: Pose6, frame: str, axis: str, direction: int, step: float
) -> tuple[np.ndarray, np.ndarray]:
    """(position, rotation matrix) after the step of motion.md 14.3, from the start pose."""
    p0 = np.array(start[:3], dtype=float)
    r0 = pose_matrix(start)
    d = direction * step
    if axis in ("x", "y", "z"):
        e = np.zeros(3)
        e["xyz".index(axis)] = 1.0
        move = d * (e if frame == "base" else r0 @ e)
        return p0 + move, r0
    rot = axis_matrix(axis[1], d)
    return p0, (rot @ r0 if frame == "base" else r0 @ rot)


@dataclass
class StepRun:
    plan: dict[str, Any]
    motion_id: str
    end_reason: str | None
    start_pose: Pose6
    end_pose: Pose6
    samples: list[Any]
    record: dict[str, Any]


def run_step(
    rig: CoreRig,
    *,
    frame: str,
    axis: str,
    direction: int,
    step: float,
) -> StepRun:
    """Plan a step, run it, wait until the arm is idle and at rest; what happened."""
    wait_idle(rig)
    time.sleep(0.1)
    start: Pose6 = rig.fake.snapshot().tool_pose
    plan = make_plan(rig, frame=frame, axis=axis, direction=direction, step=step)
    assert plan["status"] == "ready", plan["refusal"]
    sampler = Sampler(rig).start()
    result, motion_id = start_plan(rig, plan["plan_id"])
    assert result.accepted, result.code
    end = wait_motion_over(rig, motion_id, 15.0)
    wait_idle(rig, 15.0)
    time.sleep(0.15)
    samples = sampler.stop()
    end_pose: Pose6 = rig.fake.snapshot().tool_pose
    return StepRun(
        plan, motion_id, end.data["end_reason"], start, end_pose, samples, record_of(rig, motion_id)
    )


def distance_to_segment_mm(point: Sequence[float], a: Sequence[float], b: Sequence[float]) -> float:
    p, p0, p1 = np.array(point), np.array(a), np.array(b)
    ab = p1 - p0
    length2 = float(ab @ ab)
    t = 0.0 if length2 == 0.0 else min(1.0, max(0.0, float((p - p0) @ ab) / length2))
    return float(np.linalg.norm(p - (p0 + t * ab)))


def rotation_error_deg(pose: Sequence[float], expected: np.ndarray) -> float:
    return rotation_angle_deg(pose_matrix(pose).T @ expected)


def position_error_mm(pose: Sequence[float], expected: np.ndarray) -> float:
    return math.dist(pose[:3], expected)


def tool_travel_ok(rig: CoreRig) -> bool:
    return snap(rig).control.stop.latched is False


# (direction, size) per step; across the axes both directions and every size occur
TRANSLATION = {
    "x": ((1, 1.0), (-1, 5.0), (1, 10.0)),
    "y": ((-1, 1.0), (1, 5.0), (-1, 10.0)),
    "z": ((1, 10.0), (-1, 1.0), (1, 5.0)),
}
ROTATION = {
    "rx": ((1, 1.0), (-1, 5.0)),
    "ry": ((-1, 1.0), (1, 5.0)),
    "rz": ((1, 5.0), (-1, 1.0)),
}


def check_step(run: StepRun, frame: str, axis: str, direction: int, step: float) -> None:
    """Criterion 7 of M5 section 7.1 for one step, on what the fake robot did."""
    label = f"{frame} {axis} {direction * step:+g}"
    assert run.end_reason == "arrived", label
    pos, rot = expected_pose(run.start_pose, frame, axis, direction, step)
    # the fake arm's tool ends displaced by the step within 0.05 mm and 0.02 deg
    assert position_error_mm(run.end_pose, pos) <= 0.05, (label, run.end_pose, pos)
    assert rotation_error_deg(run.end_pose, rot) <= 0.02, label
    # the plan's own end pose agrees (the product's report against the fake's behaviour)
    summary = run.plan["summary"]
    assert position_error_mm(summary["end_pose"], pos) <= 0.05, label
    assert rotation_error_deg(summary["end_pose"], rot) <= 0.02, label
    assert summary["start_joints_deg"] == pytest.approx(list(run.samples[0].joints), abs=0.1)
    # every recorded pose on the way is within 0.2 mm of the straight line
    if axis in ("x", "y", "z"):
        assert summary["tool_travel_mm"] == pytest.approx(step, abs=0.05)
        for s in run.samples:
            assert distance_to_segment_mm(s.pose[:3], run.start_pose[:3], pos) <= 0.2, label
    else:
        assert summary["tool_travel_mm"] == pytest.approx(0.0, abs=0.05)
        for s in run.samples:
            assert math.dist(s.pose[:3], run.start_pose[:3]) <= 0.2, label
    # the plan's duration is within 15 % of the time taken (profile start to profile end), or one
    # 30 ms tick, which is the loop's own resolution for a very short step
    taken_s = (run.record["profile_end_ns"] - run.record["started_ns"]) / 1e9
    assert abs(summary["duration_s"] - taken_s) <= max(0.15 * summary["duration_s"], 0.035), (
        label,
        summary["duration_s"],
        taken_s,
    )
    assert run.record["kind"] == "cartesian_step"
    assert run.record["fault"] is None
    assert run.record["plan_id"] == run.plan["plan_id"]
