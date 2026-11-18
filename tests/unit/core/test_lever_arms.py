"""`lever_base_mm` of the CR3 (motion.md 2, 9.1): recomputed from the URDF, and an upper bound.

The chain is read from `third_party/dobot/ros-6axis/cr3_robot.urdf` here, with the standard
library's XML parser and numpy, independently of the product and of `backend.sim.kinematics`.
Entry j is the sum of the lengths of the joint-origin offsets of joints j+1 to 6 (joint 1 is the
first revolute joint). The flange centre is the origin of joint 6's frame. For 5,000 random poses
inside the limits the true distance from each joint's axis to the flange centre is at most the
entry (joint 6's axis passes through the flange centre: distance 0, entry 0).
"""

from __future__ import annotations

import math
from pathlib import Path
from xml.etree import ElementTree

import numpy as np
import pytest

from backend.core.models import ROBOT_MODELS

URDF = Path(__file__).resolve().parents[3] / "third_party/dobot/ros-6axis/cr3_robot.urdf"


def _numbers(text: str | None) -> list[float]:
    return [float(x) for x in (text or "").split()]


def _rotation_rpy(roll: float, pitch: float, yaw: float) -> np.ndarray:
    cr, sr, cp, sp, cy, sy = (
        math.cos(roll),
        math.sin(roll),
        math.cos(pitch),
        math.sin(pitch),
        math.cos(yaw),
        math.sin(yaw),
    )
    rx = np.array([[1, 0, 0], [0, cr, -sr], [0, sr, cr]])
    ry = np.array([[cp, 0, sp], [0, 1, 0], [-sp, 0, cp]])
    rz = np.array([[cy, -sy, 0], [sy, cy, 0], [0, 0, 1]])
    return rz @ ry @ rx


def _axis_rotation(axis: np.ndarray, angle: float) -> np.ndarray:
    axis = axis / np.linalg.norm(axis)
    x, y, z = axis
    k = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    return np.eye(3) + math.sin(angle) * k + (1.0 - math.cos(angle)) * (k @ k)


def read_chain() -> list[dict[str, object]]:
    """The six revolute joints in chain order: origin offset (m), rotation, axis, limits."""
    root = ElementTree.parse(URDF).getroot()
    joints = []
    for joint in root.findall("joint"):
        if joint.get("type") != "revolute":
            continue
        origin = joint.find("origin")
        assert origin is not None
        xyz = np.array(_numbers(origin.get("xyz")))
        rpy = _numbers(origin.get("rpy")) or [0.0, 0.0, 0.0]
        axis = joint.find("axis")
        limit = joint.find("limit")
        assert axis is not None
        assert limit is not None
        joints.append(
            {
                "xyz": xyz,
                "rot": _rotation_rpy(*rpy),
                "axis": np.array(_numbers(axis.get("xyz"))),
                "lower": float(limit.get("lower", "0")),
                "upper": float(limit.get("upper", "0")),
            }
        )
    assert len(joints) == 6
    return joints


def frames(
    chain: list[dict[str, object]], q_rad: np.ndarray
) -> tuple[list[np.ndarray], list[np.ndarray]]:
    """Origin and axis direction (both in the base frame) of every joint."""
    rotation = np.eye(3)
    position = np.zeros(3)
    origins, axes = [], []
    for joint, q in zip(chain, q_rad, strict=True):
        position = position + rotation @ joint["xyz"]  # type: ignore[operator]
        rotation = rotation @ joint["rot"]  # type: ignore[operator]
        origins.append(position.copy())
        axes.append(rotation @ (joint["axis"] / np.linalg.norm(joint["axis"])))  # type: ignore[operator]
        rotation = rotation @ _axis_rotation(joint["axis"], q)  # type: ignore[arg-type]
    return origins, axes


def test_the_levers_are_the_sums_of_the_joint_origin_offsets_of_the_later_joints() -> None:
    chain = read_chain()
    lengths_mm = [1000.0 * float(np.linalg.norm(j["xyz"])) for j in chain]  # type: ignore[arg-type]
    sums = [sum(lengths_mm[j + 1 :]) for j in range(6)]
    assert tuple(round(s, 1) for s in sums) == ROBOT_MODELS["CR3"].lever_base_mm
    assert ROBOT_MODELS["CR3"].lever_base_mm == (758.4, 758.4, 484.4, 221.0, 105.0, 0.0)


def test_for_5000_random_poses_the_distance_from_each_axis_to_the_flange_is_below_the_lever() -> (
    None
):
    chain = read_chain()
    levers = ROBOT_MODELS["CR3"].lever_base_mm
    lower = np.array([j["lower"] for j in chain])
    upper = np.array([j["upper"] for j in chain])
    rng = np.random.default_rng(20261118)
    worst = [0.0] * 6
    for _ in range(5000):
        q = rng.uniform(lower, upper)
        origins, axes = frames(chain, q)
        flange = origins[5]
        for j in range(6):
            offset = flange - origins[j]
            along = float(offset @ axes[j])
            distance_mm = 1000.0 * float(np.linalg.norm(offset - along * axes[j]))
            worst[j] = max(worst[j], distance_mm)
            assert distance_mm <= levers[j] + 1e-6, (j + 1, distance_mm, levers[j])
    # the bound is not wildly loose: the stretched arm gets within 30 % of it for the long links
    assert worst[0] > 0.7 * levers[0]
    assert worst[5] == pytest.approx(0.0, abs=1e-6)
