"""T5.6 acceptance (8) for ``backend/control/orientation.py``, with BOARD.md rulings 53 and 56
(motion.md 15).

Reported quaternions are made here with ``backend.sim.kinematics`` (the fake robot's own rotation
code), never with ``backend.control.rotation``. Spacings between poses are chosen clearly above or
below ``CONVENTION_DISTINCT_DEG`` (2.5 deg), never on it, and quaternion distances and lengths
at 0.4 and 2 times their tolerances (ruling 52's rule applied here too).
"""

from __future__ import annotations

import math
import socket
from collections.abc import Iterator, Sequence

import numpy as np
import pytest

from backend.control.orientation import (
    CONVENTION_BUCKET_DEG,
    CONVENTION_DISTINCT_DEG,
    CONVENTION_FAIL_COUNT,
    CONVENTION_MATCH,
    CONVENTION_MIN_POSES,
    QUATERNION_LENGTH_TOL,
    ConventionVerifier,
)
from backend.sim import FakeRobot, FakeRobotConfig
from backend.sim.kinematics import (
    EulerConvention,
    euler_to_matrix,
    matrix_to_euler,
    matrix_to_quaternion,
)
from tests.conftest import FakeRobotFactory
from tests.support import connect, read_packets, unpack_packet

CONV = {"xyz_fixed": EulerConvention.XYZ_FIXED, "zyx_fixed": EulerConvention.ZYX_FIXED}
OTHER = {"xyz_fixed": "zyx_fixed", "zyx_fixed": "xyz_fixed"}

# Orientations far apart from each other, each turned about at least two axes so that the two
# conventions give clearly different rotations for the same three angles.
POSES: tuple[tuple[float, float, float], ...] = (
    (30.0, 40.0, 50.0),
    (-60.0, 20.0, 110.0),
    (120.0, -35.0, -70.0),
    (-150.0, 55.0, 15.0),
)
# Turns about one axis only: both conventions give the same rotation.
BOTH_MATCH: tuple[tuple[float, float, float], ...] = ((0.0, 0.0, 30.0), (45.0, 0.0, 0.0))


def quaternion(angles: Sequence[float], convention: str) -> tuple[float, float, float, float]:
    return matrix_to_quaternion(euler_to_matrix(*angles, CONV[convention]))


def turned(q: Sequence[float], axis: Sequence[float], deg: float) -> tuple[float, ...]:
    """``q`` followed by a turn of ``deg`` about the unit ``axis`` (a quaternion product)."""
    half = math.radians(deg) / 2.0
    ax = np.asarray(axis, dtype=float) / np.linalg.norm(axis)
    w2, x2, y2, z2 = math.cos(half), *(math.sin(half) * ax)
    w1, x1, y1, z1 = q
    return (
        w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2,
        w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
        w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2,
        w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2,
    )


def angles_turned(angles: Sequence[float], deg: float, convention: str) -> tuple[float, ...]:
    """The angles of ``angles`` turned by ``deg`` about a fixed oblique axis (a rotation of
    exactly ``deg``), in ``convention``."""
    r = euler_to_matrix(*angles, CONV[convention])
    ax = np.array([1.0, 2.0, -1.0]) / math.sqrt(6.0)
    t = math.radians(deg)
    k = np.array([[0, -ax[2], ax[1]], [ax[2], 0, -ax[0]], [-ax[1], ax[0], 0]])
    turn = np.eye(3) + math.sin(t) * k + (1 - math.cos(t)) * (k @ k)
    return matrix_to_euler(r @ turn, CONV[convention])


def feed(v: ConventionVerifier, poses: Sequence[Sequence[float]], convention: str) -> None:
    for angles in poses:
        v.update(angles, quaternion(angles, convention))


def verified(convention: str) -> ConventionVerifier:
    v = ConventionVerifier()
    feed(v, POSES[:3], convention)
    assert v.status == "verified"
    assert v.convention == convention
    return v


def test_constants_are_those_of_motion_md() -> None:
    assert CONVENTION_MATCH == 0.001
    assert CONVENTION_BUCKET_DEG == 5.0
    assert CONVENTION_DISTINCT_DEG == 2.5
    assert CONVENTION_MIN_POSES == 3
    assert CONVENTION_FAIL_COUNT == 3
    assert QUATERNION_LENGTH_TOL == 0.001


def test_a_new_verifier_is_unavailable() -> None:
    v = ConventionVerifier()
    assert v.status == "unavailable"
    assert v.convention is None
    assert v.poses_needed == CONVENTION_MIN_POSES
    assert dict(v.discriminating_poses) == {"xyz_fixed": 0, "zyx_fixed": 0}


@pytest.mark.parametrize(
    "q",
    [
        (0.0, 0.0, 0.0, 0.0),
        (1.0 + 2.0 * QUATERNION_LENGTH_TOL, 0.0, 0.0, 0.0),
        (1.0 - 2.0 * QUATERNION_LENGTH_TOL, 0.0, 0.0, 0.0),
        (math.nan, 0.0, 0.0, 1.0),
        (math.inf, 0.0, 0.0, 0.0),
        (0.5, 0.5, 0.5),
        (),
    ],
)
def test_a_view_without_a_usable_quaternion_changes_nothing(q: tuple[float, ...]) -> None:
    v = ConventionVerifier()
    v.update(POSES[0], q)
    assert v.status == "unavailable"
    w = verified("xyz_fixed")
    for _ in range(10):
        w.update(POSES[3], q)
    assert w.status == "verified"  # not an evaluation: nothing counts against it


@pytest.mark.parametrize("angles", [(math.nan, 0.0, 0.0), (0.0, math.inf, 0.0), (1.0, 2.0)])
def test_a_view_with_unusable_angles_changes_nothing(angles: tuple[float, ...]) -> None:
    v = ConventionVerifier()
    v.update(angles, (1.0, 0.0, 0.0, 0.0))
    assert v.status == "unavailable"


def test_a_quaternion_within_the_length_tolerance_is_usable() -> None:
    v = ConventionVerifier()
    q = quaternion(POSES[0], "xyz_fixed")
    scale = 1.0 + 0.4 * QUATERNION_LENGTH_TOL
    v.update(POSES[0], tuple(c * scale for c in q))
    assert v.status == "unverified"
    assert v.discriminating_poses["xyz_fixed"] == 1


# -- the table of evaluations ----------------------------------------------------------------------


@pytest.mark.parametrize("convention", ["xyz_fixed", "zyx_fixed"])
def test_exactly_one_match_counts_the_pose_and_excludes_the_other(convention: str) -> None:
    v = ConventionVerifier()
    feed(v, POSES[:1], convention)
    assert v.status == "unverified"
    assert v.discriminating_poses[convention] == 1
    assert v.discriminating_poses[OTHER[convention]] == 0
    assert v.poses_needed == 2
    # The other convention is excluded: its matches can never verify it.
    feed(v, POSES, OTHER[convention])
    assert v.status != "verified"


@pytest.mark.parametrize("convention", ["xyz_fixed", "zyx_fixed"])
def test_both_matching_changes_nothing(convention: str) -> None:
    v = ConventionVerifier()
    for _ in range(5):
        feed(v, BOTH_MATCH, convention)
    assert v.status == "unverified"  # a usable quaternion has been seen
    assert dict(v.discriminating_poses) == {"xyz_fixed": 0, "zyx_fixed": 0}
    assert v.poses_needed == 3


def test_neither_matching_before_verification_leaves_it_unverified() -> None:
    v = ConventionVerifier()
    for angles in POSES:
        v.update(angles, turned(quaternion(angles, "xyz_fixed"), (0, 0, 1), 10.0))
    assert v.status == "unverified"
    assert dict(v.discriminating_poses) == {"xyz_fixed": 0, "zyx_fixed": 0}
    feed(v, POSES[:3], "xyz_fixed")
    assert v.status == "verified"


@pytest.mark.parametrize("convention", ["xyz_fixed", "zyx_fixed"])
def test_three_poses_in_three_places_verify(convention: str) -> None:
    v = ConventionVerifier()
    feed(v, POSES[:2], convention)
    assert v.status == "unverified"
    assert v.poses_needed == 1
    feed(v, POSES[2:3], convention)
    assert v.status == "verified"
    assert v.convention == convention
    assert v.poses_needed == 0
    assert v.discriminating_poses[convention] == 3


@pytest.mark.parametrize("convention", ["xyz_fixed", "zyx_fixed"])
def test_a_negated_quaternion_is_the_same_rotation(convention: str) -> None:
    v = ConventionVerifier()
    for angles in POSES[:3]:
        v.update(angles, tuple(-c for c in quaternion(angles, convention)))
    assert v.convention == convention


@pytest.mark.parametrize(("factor", "matches"), [(0.4, True), (2.0, False)])
def test_the_match_tolerance(factor: float, matches: bool) -> None:
    # A turn of theta changes the quaternion by 2 sin(theta / 4) ~ theta / 2 (rad).
    theta_deg = math.degrees(2.0 * factor * CONVENTION_MATCH)
    v = ConventionVerifier()
    for angles in POSES[:3]:
        v.update(angles, turned(quaternion(angles, "zyx_fixed"), (1, -1, 2), theta_deg))
    assert (v.status == "verified") is matches


# -- one pose never counts as two (rulings 53, 56) -------------------------------------------------


@pytest.mark.parametrize("spacing_deg", [0.3, 1.0, 2.0])
def test_poses_closer_than_the_distinct_distance_count_once(spacing_deg: float) -> None:
    v = ConventionVerifier()
    base = POSES[0]
    for k in range(6):
        feed(v, [angles_turned(base, spacing_deg * k / 5.0, "xyz_fixed")], "xyz_fixed")
    assert v.discriminating_poses["xyz_fixed"] == 1
    assert v.status == "unverified"


def test_a_still_pose_jittering_across_a_bucket_boundary_counts_once() -> None:
    # 12.5 deg is the edge between buckets 2 and 3 (round half to even aside): jitter of
    # +/- 0.05 deg around it puts the views in two buckets, but they are one pose.
    v = ConventionVerifier()
    for k in range(20):
        jitter = 0.05 if k % 2 else -0.05
        angles = (12.5 + jitter, 32.5 - jitter, 47.5 + jitter)
        feed(v, [angles], "xyz_fixed")
    assert v.discriminating_poses["xyz_fixed"] == 1
    assert v.status == "unverified"


def test_a_pose_at_plus_and_minus_180_counts_once() -> None:
    v = ConventionVerifier()
    for rx in (179.95, -179.95, 180.0, -179.99):
        feed(v, [(rx, 30.0, 40.0)], "zyx_fixed")
    assert v.discriminating_poses["zyx_fixed"] == 1


@pytest.mark.parametrize("spacing_deg", [6.0, 12.0])
def test_poses_clearly_farther_apart_count_separately(spacing_deg: float) -> None:
    v = ConventionVerifier()
    base = POSES[1]
    feed(
        v,
        [angles_turned(base, spacing_deg * k, "xyz_fixed") for k in range(3)],
        "xyz_fixed",
    )
    assert v.discriminating_poses["xyz_fixed"] == 3
    assert v.status == "verified"


def test_a_pose_near_one_already_counted_does_not_count_even_after_others() -> None:
    v = ConventionVerifier()
    feed(v, [POSES[0], POSES[1]], "xyz_fixed")
    feed(v, [angles_turned(POSES[0], 1.0, "xyz_fixed")], "xyz_fixed")
    assert v.discriminating_poses["xyz_fixed"] == 2
    assert v.status == "unverified"


# -- contradictions --------------------------------------------------------------------------------


def test_both_excluded_is_contradicted_and_final() -> None:
    v = ConventionVerifier()
    feed(v, POSES[:1], "xyz_fixed")  # excludes zyx
    feed(v, POSES[1:2], "zyx_fixed")  # excludes xyz
    assert v.status == "contradicted"
    assert v.convention is None
    assert v.poses_needed == 0
    feed(v, POSES, "xyz_fixed")
    assert v.status == "contradicted"


@pytest.mark.parametrize("convention", ["xyz_fixed", "zyx_fixed"])
def test_three_consecutive_mismatches_after_verified_contradict_for_good(convention: str) -> None:
    v = verified(convention)
    for k in range(CONVENTION_FAIL_COUNT - 1):
        v.update(POSES[k], turned(quaternion(POSES[k], convention), (0, 0, 1), 5.0))
        assert v.status == "verified"
    v.update(POSES[3], turned(quaternion(POSES[3], convention), (0, 0, 1), 5.0))
    assert v.status == "contradicted"
    assert v.convention is None
    for _ in range(5):
        feed(v, POSES, convention)
    assert v.status == "contradicted"


@pytest.mark.parametrize("convention", ["xyz_fixed", "zyx_fixed"])
def test_a_match_of_the_other_convention_alone_after_verified_contradicts_at_once(
    convention: str,
) -> None:
    # It excludes the verified convention, which was "never excluded" (motion.md 15), and the
    # other one was excluded long ago: both are excluded.
    v = verified(convention)
    feed(v, POSES[3:4], OTHER[convention])
    assert v.status == "contradicted"
    feed(v, POSES, convention)
    assert v.status == "contradicted"


def test_a_match_between_mismatches_starts_the_count_again() -> None:
    v = verified("xyz_fixed")
    bad = turned(quaternion(POSES[3], "xyz_fixed"), (0, 1, 0), 5.0)
    for _ in range(4):
        v.update(POSES[3], bad)
        v.update(POSES[3], bad)
        feed(v, [POSES[0]], "xyz_fixed")  # matches the verified convention
        feed(v, BOTH_MATCH[:1], "xyz_fixed")  # both match: also a match of the verified one
    assert v.status == "verified"
    # Unusable views between mismatches neither count nor reset.
    v.update(POSES[3], bad)
    v.update(POSES[3], (0.0, 0.0, 0.0, 0.0))
    v.update(POSES[3], bad)
    assert v.status == "verified"
    v.update(POSES[3], bad)
    assert v.status == "contradicted"


def test_poses_needed_follows_the_convention_nearest_to_verified() -> None:
    v = ConventionVerifier()
    v.update(BOTH_MATCH[0], quaternion(BOTH_MATCH[0], "xyz_fixed"))
    assert v.poses_needed == 3
    feed(v, POSES[:2], "zyx_fixed")
    assert v.poses_needed == 1
    assert v.discriminating_poses["zyx_fixed"] == 2


# -- the real feedback of the fake robot -----------------------------------------------------------


def _views(robot: FakeRobot, joints: Sequence[Sequence[float]]) -> Iterator[tuple[tuple, tuple]]:
    sock: socket.socket = connect(robot.host, robot.feedback_port)
    try:
        for q in joints:
            robot.set_joints(q)
            packet = unpack_packet(read_packets(sock, 3)[-1])
            tool = packet["tool_vector_actual"]
            quat = packet["actual_quaternion"]
            assert isinstance(tool, tuple)
            assert isinstance(quat, tuple)
            yield tuple(tool[3:6]), tuple(quat)
    finally:
        sock.close()


JOINTS = (
    (106.075073, 2.879166, 68.326088, 16.651398, -96.545937, 78.707039),
    (80.0, 10.0, 60.0, 40.0, -70.0, 20.0),
    (130.0, -5.0, 75.0, -10.0, -120.0, 140.0),
)


@pytest.mark.parametrize("convention", ["xyz_fixed", "zyx_fixed"])
def test_the_fake_robots_feedback_verifies_its_own_convention(
    fake_robot_factory: FakeRobotFactory, convention: str
) -> None:
    robot = fake_robot_factory(FakeRobotConfig(euler_convention=CONV[convention]))
    v = ConventionVerifier()
    for angles, quat in _views(robot, JOINTS):
        v.update(angles, quat)
    assert v.status == "verified"
    assert v.convention == convention


def test_the_fake_robots_turned_quaternions_never_verify(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    robot = fake_robot_factory()
    robot.faults.quaternion_offset_deg = 2.0
    v = ConventionVerifier()
    for angles, quat in _views(robot, JOINTS):
        v.update(angles, quat)
    assert v.status == "unverified"


def test_a_quaternion_offset_after_verification_contradicts(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    robot = fake_robot_factory()
    v = ConventionVerifier()
    for angles, quat in _views(robot, JOINTS):
        v.update(angles, quat)
    assert v.status == "verified"
    robot.faults.quaternion_offset_deg = 1.0
    for angles, quat in _views(robot, JOINTS):
        v.update(angles, quat)
    assert v.status == "contradicted"


def test_a_controller_that_sends_no_quaternion_stays_unavailable(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    robot = fake_robot_factory(FakeRobotConfig(quaternion_populated=False))
    v = ConventionVerifier()
    for angles, quat in _views(robot, JOINTS):
        v.update(angles, quat)
    assert v.status == "unavailable"
    assert v.poses_needed == CONVENTION_MIN_POSES
