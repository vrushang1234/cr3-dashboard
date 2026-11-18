"""T5.3 acceptance (6) for ``backend/control/rotation.py`` (motion.md 14.1, preflight.md C13,
ruling 39).

The functions are compared with ``backend.sim.kinematics`` (numpy) to 1e-9 for 10,000 random
rotations in both conventions; the table of 14.1 is recomputed here; at and near gimbal lock
orientations are compared as rotations (the angle between them), never angle by angle.
"""

from __future__ import annotations

import math
import random

import numpy as np
import pytest

from backend.control.rotation import (
    angle_between_deg,
    axis_rotation,
    euler_to_matrix,
    euler_to_quaternion,
    interpolate,
    matrix_to_euler,
    multiply,
    quaternion_distance,
    rotate,
    transpose,
)
from backend.sim import kinematics as sim

CONVENTIONS = ("xyz_fixed", "zyx_fixed")
SIM_CONVENTION = {
    "xyz_fixed": sim.EulerConvention.XYZ_FIXED,
    "zyx_fixed": sim.EulerConvention("zyx_fixed"),
}
N_RANDOM = 10_000
TOL = 1e-9
I3 = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


def as_np(m) -> np.ndarray:
    return np.array(m, dtype=float)


def wrap_deg(x: float) -> float:
    return (x + 180.0) % 360.0 - 180.0


def rotation_angle_deg(a: np.ndarray, b: np.ndarray) -> float:
    """Independent angle between two rotations, via the quaternion of a^T b (well conditioned)."""
    w, x, y, z = sim.matrix_to_quaternion(a.T @ b)
    return math.degrees(2.0 * math.atan2(math.sqrt(x * x + y * y + z * z), abs(w)))


def random_angles(rng: random.Random) -> tuple[float, float, float]:
    return rng.uniform(-180, 180), rng.uniform(-89.0, 89.0), rng.uniform(-180, 180)


# -- elementary rotations and products -------------------------------------------------------------


def test_axis_rotations_are_the_elementary_matrices_of_c13() -> None:
    assert as_np(axis_rotation("x", 90.0)) == pytest.approx(
        np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]]), abs=1e-15
    )
    assert as_np(axis_rotation("y", 90.0)) == pytest.approx(
        np.array([[0, 0, 1], [0, 1, 0], [-1, 0, 0]]), abs=1e-15
    )
    assert as_np(axis_rotation("z", 90.0)) == pytest.approx(
        np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1]]), abs=1e-15
    )
    c, s = math.cos(math.radians(30.0)), math.sin(math.radians(30.0))
    assert as_np(axis_rotation("z", 30.0)) == pytest.approx(
        np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]]), abs=1e-15
    )


@pytest.mark.parametrize("axis", ["w", "X", "", "xy"])
def test_an_unknown_axis_is_refused(axis: str) -> None:
    with pytest.raises(ValueError, match=r"."):
        axis_rotation(axis, 10.0)  # type: ignore[arg-type]


@pytest.mark.parametrize("angle", [math.nan, math.inf, -math.inf])
def test_non_finite_angles_are_refused_everywhere(angle: float) -> None:
    with pytest.raises(ValueError, match=r"."):
        axis_rotation("x", angle)
    for convention in CONVENTIONS:
        with pytest.raises(ValueError, match=r"."):
            euler_to_matrix(angle, 0.0, 0.0, convention)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match=r"."):
            euler_to_quaternion(0.0, angle, 0.0, convention)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=r"."):
        interpolate(I3, I3, angle)


def test_an_unknown_convention_is_refused() -> None:
    with pytest.raises(ValueError, match=r"."):
        euler_to_matrix(1.0, 2.0, 3.0, "xyz_moving")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=r"."):
        matrix_to_euler(I3, "zyx")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=r"."):
        euler_to_quaternion(1.0, 2.0, 3.0, "XYZ_FIXED")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "matrix",
    [
        ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
        ((1.0, 0.0), (0.0, 1.0), (0.0, 0.0)),
        ((1.0, 0.0, 0.0), (0.0, math.nan, 0.0), (0.0, 0.0, 1.0)),
        ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, math.inf)),
    ],
)
def test_malformed_matrices_are_refused(matrix) -> None:
    for call in (
        lambda: matrix_to_euler(matrix, "xyz_fixed"),
        lambda: transpose(matrix),
        lambda: multiply(matrix, I3),
        lambda: multiply(I3, matrix),
        lambda: rotate(matrix, (1.0, 2.0, 3.0)),
        lambda: angle_between_deg(matrix, I3),
    ):
        with pytest.raises(ValueError, match=r"."):
            call()


@pytest.mark.parametrize("vector", [(1.0, 2.0), (1.0, 2.0, 3.0, 4.0), (1.0, math.nan, 0.0)])
def test_malformed_vectors_are_refused(vector: tuple[float, ...]) -> None:
    with pytest.raises(ValueError, match=r"."):
        rotate(I3, vector)


def test_multiply_transpose_rotate_against_numpy() -> None:
    rng = random.Random(7)
    for _ in range(500):
        a = euler_to_matrix(*random_angles(rng), "xyz_fixed")
        b = euler_to_matrix(*random_angles(rng), "zyx_fixed")
        v = (rng.uniform(-500, 500), rng.uniform(-500, 500), rng.uniform(-500, 500))
        assert as_np(multiply(a, b)) == pytest.approx(as_np(a) @ as_np(b), abs=1e-12)
        assert as_np(transpose(a)) == pytest.approx(as_np(a).T, abs=0)
        assert np.array(rotate(a, v)) == pytest.approx(as_np(a) @ np.array(v), abs=1e-9)
    # Shapes of the results: three row tuples of floats.
    m = multiply(I3, I3)
    assert isinstance(m, tuple)
    assert len(m) == 3
    assert all(len(r) == 3 for r in m)


def test_euler_to_matrix_is_the_c13_product_in_both_conventions() -> None:
    rx, ry, rz = 10.0, -20.0, 35.0
    x, y, z = (as_np(axis_rotation(a, v)) for a, v in (("x", rx), ("y", ry), ("z", rz)))
    assert as_np(euler_to_matrix(rx, ry, rz, "xyz_fixed")) == pytest.approx(z @ y @ x, abs=1e-15)
    assert as_np(euler_to_matrix(rx, ry, rz, "zyx_fixed")) == pytest.approx(x @ y @ z, abs=1e-15)


# -- agreement with backend.sim.kinematics over 10,000 rotations -----------------------------------


@pytest.mark.parametrize("convention", CONVENTIONS)
def test_euler_to_matrix_agrees_with_the_simulator(convention: str) -> None:
    rng = random.Random(1)
    for _ in range(N_RANDOM):
        rx, ry, rz = rng.uniform(-360, 360), rng.uniform(-180, 180), rng.uniform(-360, 360)
        ours = as_np(euler_to_matrix(rx, ry, rz, convention))  # type: ignore[arg-type]
        theirs = sim.euler_to_matrix(rx, ry, rz, SIM_CONVENTION[convention])
        assert np.max(np.abs(ours - theirs)) <= TOL


@pytest.mark.parametrize("convention", CONVENTIONS)
def test_matrix_to_euler_agrees_with_the_simulator_away_from_gimbal_lock(convention: str) -> None:
    rng = random.Random(2)
    for _ in range(N_RANDOM):
        m = sim.euler_to_matrix(*random_angles(rng), SIM_CONVENTION[convention])
        ours = matrix_to_euler(tuple(map(tuple, m.tolist())), convention)  # type: ignore[arg-type]
        theirs = sim.matrix_to_euler(m, SIM_CONVENTION[convention])
        for a, b in zip(ours, theirs, strict=True):
            assert abs(wrap_deg(a - b)) <= TOL
        assert -90.0 <= ours[1] <= 90.0
        assert -180.0 <= ours[0] <= 180.0
        assert -180.0 <= ours[2] <= 180.0
        back = as_np(euler_to_matrix(*ours, convention))  # type: ignore[arg-type]
        assert np.max(np.abs(back - m)) <= TOL


@pytest.mark.parametrize("convention", CONVENTIONS)
def test_matrix_to_euler_follows_the_table_of_14_1(convention: str) -> None:
    rng = random.Random(3)
    for _ in range(2000):
        m = euler_to_matrix(*random_angles(rng), convention)  # type: ignore[arg-type]
        r = m
        if convention == "xyz_fixed":
            ry = math.degrees(math.asin(-r[2][0]))
            rx = math.degrees(math.atan2(r[2][1], r[2][2]))
            rz = math.degrees(math.atan2(r[1][0], r[0][0]))
        else:
            ry = math.degrees(math.asin(r[0][2]))
            rx = math.degrees(math.atan2(-r[1][2], r[2][2]))
            rz = math.degrees(math.atan2(-r[0][1], r[0][0]))
        got = matrix_to_euler(m, convention)  # type: ignore[arg-type]
        assert got == pytest.approx((rx, ry, rz), abs=TOL)


@pytest.mark.parametrize("convention", CONVENTIONS)
def test_quaternions_agree_with_the_simulator(convention: str) -> None:
    rng = random.Random(4)
    for _ in range(N_RANDOM):
        angles = rng.uniform(-360, 360), rng.uniform(-180, 180), rng.uniform(-360, 360)
        q = euler_to_quaternion(*angles, convention)  # type: ignore[arg-type]
        ref = sim.matrix_to_quaternion(sim.euler_to_matrix(*angles, SIM_CONVENTION[convention]))
        assert abs(math.sqrt(sum(c * c for c in q)) - 1.0) <= 1e-12
        assert q[0] >= 0.0
        diff = min(
            math.dist(q, ref), math.dist(q, tuple(-c for c in ref))
        )  # w == 0 leaves the sign free
        assert diff <= TOL


# -- gimbal lock (14.1 table, ruling 39) -----------------------------------------------------------


@pytest.mark.parametrize("ry", [90.0, -90.0])
@pytest.mark.parametrize(("rx", "rz"), [(30.0, 40.0), (-170.0, 25.0), (0.0, 0.0), (90.0, -90.0)])
def test_at_gimbal_lock_the_simplified_rule_reproduces_the_matrix(
    ry: float, rx: float, rz: float
) -> None:
    for convention in CONVENTIONS:
        m = euler_to_matrix(rx, ry, rz, convention)  # type: ignore[arg-type]
        got = matrix_to_euler(m, convention)  # type: ignore[arg-type]
        if convention == "xyz_fixed":
            assert got[0] == 0.0
            assert got[2] == pytest.approx(math.degrees(math.atan2(-m[0][1], m[1][1])), abs=TOL)
        else:
            assert got[2] == 0.0
            assert got[0] == pytest.approx(math.degrees(math.atan2(m[2][1], m[1][1])), abs=TOL)
        assert abs(got[1]) == pytest.approx(90.0, abs=1e-6)
        back = euler_to_matrix(*got, convention)  # type: ignore[arg-type]
        assert rotation_angle_deg(as_np(back), as_np(m)) <= 1e-9
        # And the simulator's own decomposition gives the same rotation (it may choose other
        # angles at the lock, so only the rotations are compared).
        theirs = sim.matrix_to_euler(as_np(m), SIM_CONVENTION[convention])
        their_m = sim.euler_to_matrix(*theirs, SIM_CONVENTION[convention])
        assert rotation_angle_deg(as_np(back), their_m) <= 1e-9


@pytest.mark.parametrize("convention", CONVENTIONS)
@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_just_outside_the_ruling_39_band_the_full_rule_applies(
    convention: str, sign: float
) -> None:
    # cos ry = 1e-5: sin ry = 1 - 5e-11, inside the old 1e-9 band, outside the 1e-12 band.
    ry = sign * (90.0 - math.degrees(1e-5))
    assert 1 - 1e-9 < abs(math.sin(math.radians(ry))) < 1 - 1e-12
    m = euler_to_matrix(30.0, ry, 40.0, convention)  # type: ignore[arg-type]
    got = matrix_to_euler(m, convention)  # type: ignore[arg-type]
    # Not the simplified rule (which would put 0 in rx or rz): the angles come back.
    assert got == pytest.approx((30.0, ry, 40.0), abs=1e-6)
    back = euler_to_matrix(*got, convention)  # type: ignore[arg-type]
    assert rotation_angle_deg(as_np(back), as_np(m)) <= 1e-8


@pytest.mark.parametrize("convention", CONVENTIONS)
@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_inside_the_ruling_39_band_the_simplified_rule_applies(
    convention: str, sign: float
) -> None:
    # cos ry = 1e-7: sin ry = 1 - 5e-15, inside the 1e-12 band.
    ry = sign * (90.0 - math.degrees(1e-7))
    m = euler_to_matrix(30.0, ry, 40.0, convention)  # type: ignore[arg-type]
    got = matrix_to_euler(m, convention)  # type: ignore[arg-type]
    assert (got[0] if convention == "xyz_fixed" else got[2]) == 0.0
    back = euler_to_matrix(*got, convention)  # type: ignore[arg-type]
    # Ruling 39: at most 0.00016 deg measured inside the band; far below FK_ANGLE_TOL_DEG.
    assert rotation_angle_deg(as_np(back), as_np(m)) <= 0.0002


@pytest.mark.parametrize("convention", CONVENTIONS)
def test_near_gimbal_lock_every_decomposition_reproduces_the_rotation(convention: str) -> None:
    rng = random.Random(5)
    for _ in range(3000):
        ry = rng.choice([1.0, -1.0]) * (90.0 - abs(rng.gauss(0.0, 1e-3)))
        rx, rz = rng.uniform(-180, 180), rng.uniform(-180, 180)
        m = euler_to_matrix(rx, ry, rz, convention)  # type: ignore[arg-type]
        got = matrix_to_euler(m, convention)  # type: ignore[arg-type]
        assert all(math.isfinite(a) for a in got)
        back = euler_to_matrix(*got, convention)  # type: ignore[arg-type]
        assert rotation_angle_deg(as_np(back), as_np(m)) <= 0.0002
        theirs = sim.matrix_to_euler(as_np(m), SIM_CONVENTION[convention])
        their_m = sim.euler_to_matrix(*theirs, SIM_CONVENTION[convention])
        assert rotation_angle_deg(as_np(back), their_m) <= 0.0002


# -- angle between ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("axis", "angle", "expected"),
    [("z", 30.0, 30.0), ("x", -45.0, 45.0), ("y", 180.0, 180.0), ("z", 190.0, 170.0)],
)
def test_angle_between_literal(axis: str, angle: float, expected: float) -> None:
    got = angle_between_deg(I3, axis_rotation(axis, angle))  # type: ignore[arg-type]
    assert got == pytest.approx(expected, abs=1e-9)


@pytest.mark.parametrize("angle", [1e-3, 0.01, 179.999, 179.9999])
def test_angle_between_is_accurate_near_zero_and_half_a_turn(angle: float) -> None:
    a = euler_to_matrix(12.0, -34.0, 56.0, "xyz_fixed")
    b = multiply(a, axis_rotation("y", angle))
    assert angle_between_deg(a, b) == pytest.approx(angle, abs=1e-8)
    assert angle_between_deg(a, a) == pytest.approx(0.0, abs=1e-6)


def test_angle_between_against_an_independent_calculation() -> None:
    rng = random.Random(6)
    for _ in range(3000):
        a = euler_to_matrix(*random_angles(rng), "xyz_fixed")
        b = euler_to_matrix(*random_angles(rng), "zyx_fixed")
        got = angle_between_deg(a, b)
        assert 0.0 <= got <= 180.0
        assert got == pytest.approx(rotation_angle_deg(as_np(a), as_np(b)), abs=1e-7)
        assert angle_between_deg(b, a) == pytest.approx(got, abs=1e-9)


# -- interpolation ---------------------------------------------------------------------------------


def test_interpolate_returns_the_ends_exactly() -> None:
    rng = random.Random(8)
    for _ in range(500):
        a = euler_to_matrix(*random_angles(rng), "xyz_fixed")
        b = euler_to_matrix(*random_angles(rng), "xyz_fixed")
        assert interpolate(a, b, 0.0) == a
        assert interpolate(a, b, 1.0) == b


@pytest.mark.parametrize("fraction", [-1e-9, 1.000001, -1.0, 2.0])
def test_interpolate_refuses_a_fraction_outside_0_to_1(fraction: float) -> None:
    with pytest.raises(ValueError, match=r"."):
        interpolate(I3, axis_rotation("z", 10.0), fraction)


def test_interpolation_steps_are_equal_angles_about_one_axis() -> None:
    rng = random.Random(9)
    for _ in range(300):
        a = euler_to_matrix(*random_angles(rng), "xyz_fixed")
        b = euler_to_matrix(*random_angles(rng), "xyz_fixed")
        theta = angle_between_deg(a, b)
        if theta > 179.0:
            continue
        steps = rng.randint(4, 40)
        frames = [interpolate(a, b, k / steps) for k in range(steps + 1)]
        for k in range(steps):
            assert angle_between_deg(frames[k], frames[k + 1]) == pytest.approx(
                theta / steps, abs=1e-7
            )
            assert angle_between_deg(a, frames[k]) == pytest.approx(theta * k / steps, abs=1e-7)
        # One fixed axis: the relative rotation from a is a power of the same rotation, so
        # a^T f_k and a^T b share their axis.
        rel_b = as_np(transpose(a)) @ as_np(b)
        q_b = np.array(sim.matrix_to_quaternion(rel_b))
        for k in range(1, steps):
            q_k = np.array(sim.matrix_to_quaternion(as_np(transpose(a)) @ as_np(frames[k])))
            axis_b = q_b[1:] / np.linalg.norm(q_b[1:])
            axis_k = q_k[1:] / np.linalg.norm(q_k[1:])
            assert abs(float(axis_b @ axis_k)) == pytest.approx(1.0, abs=1e-9)


def test_interpolation_takes_the_shorter_way_round() -> None:
    mid = interpolate(I3, axis_rotation("z", 190.0), 0.5)  # 190 one way is 170 the other
    assert as_np(mid) == pytest.approx(as_np(axis_rotation("z", -85.0)), abs=1e-12)


def test_interpolate_about_a_tool_axis_matches_the_step_rule_of_14_3() -> None:
    r0 = euler_to_matrix(170.0, -10.0, 45.0, "xyz_fixed")
    goal_tool = multiply(r0, axis_rotation("x", 5.0))  # R_0 Rot(axis, d)
    goal_base = multiply(axis_rotation("y", -5.0), r0)  # Rot(axis, d) R_0
    for lam in (0.0, 0.25, 0.5, 0.75, 1.0):
        expect_tool = multiply(r0, axis_rotation("x", 5.0 * lam))
        expect_base = multiply(axis_rotation("y", -5.0 * lam), r0)
        assert as_np(interpolate(r0, goal_tool, lam)) == pytest.approx(
            as_np(expect_tool), abs=1e-12
        )
        assert as_np(interpolate(r0, goal_base, lam)) == pytest.approx(
            as_np(expect_base), abs=1e-12
        )


# -- quaternion distance (preflight.md C13) --------------------------------------------------------


def test_quaternion_distance_literal() -> None:
    assert quaternion_distance((1, 0, 0, 0), (1, 0, 0, 0)) == 0.0
    assert quaternion_distance((1, 0, 0, 0), (-1, 0, 0, 0)) == 0.0  # q and -q: one rotation
    assert quaternion_distance((2, 0, 0, 0), (0.5, 0, 0, 0)) == pytest.approx(0.0)  # normalised
    assert quaternion_distance((1, 0, 0, 0), (0, 1, 0, 0)) == pytest.approx(math.sqrt(2.0))
    h = math.sqrt(0.5)
    assert quaternion_distance((1, 0, 0, 0), (h, h, 0, 0)) == pytest.approx(
        math.sqrt((1 - h) ** 2 + h * h)
    )
    assert quaternion_distance((1, 0, 0, 0), (-h, h, 0, 0)) == pytest.approx(
        math.sqrt((1 - h) ** 2 + h * h)
    )


@pytest.mark.parametrize(
    "bad",
    [(0, 0, 0, 0), (1, 0, 0), (1, 0, 0, 0, 0), (math.nan, 0, 0, 1), (math.inf, 0, 0, 0)],
)
def test_quaternion_distance_refuses_bad_quaternions(bad: tuple[float, ...]) -> None:
    with pytest.raises(ValueError, match=r"."):
        quaternion_distance(bad, (1, 0, 0, 0))
    with pytest.raises(ValueError, match=r"."):
        quaternion_distance((1, 0, 0, 0), bad)


def test_quaternions_of_the_two_conventions_tell_a_general_pose_apart() -> None:
    a = euler_to_quaternion(30.0, 20.0, 10.0, "xyz_fixed")
    b = euler_to_quaternion(30.0, 20.0, 10.0, "zyx_fixed")
    assert quaternion_distance(a, b) > 0.001
    # And a pose with only one non-zero angle cannot.
    a = euler_to_quaternion(0.0, 20.0, 0.0, "xyz_fixed")
    b = euler_to_quaternion(0.0, 20.0, 0.0, "zyx_fixed")
    assert quaternion_distance(a, b) <= 1e-12
