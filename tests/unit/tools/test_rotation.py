"""backend.tools.rotation against the independent implementation in backend.sim.kinematics."""

import math

import numpy as np
import pytest

from backend.sim.kinematics import EulerConvention, euler_to_matrix, matrix_to_quaternion
from backend.tools.rotation import euler_to_quaternion, quaternion_error, wrapped_difference_deg

CONVENTIONS = [("xyz_fixed", EulerConvention.XYZ_FIXED), ("zyx_fixed", EulerConvention.ZYX_FIXED)]


@pytest.mark.parametrize(("name", "convention"), CONVENTIONS)
def test_euler_to_quaternion_agrees_with_the_kinematics_module(
    name: str, convention: EulerConvention
) -> None:
    rng = np.random.default_rng(20261117)
    for _ in range(1000):
        rx, ry, rz = (float(v) for v in rng.uniform(-180.0, 180.0, 3))
        ours = euler_to_quaternion(rx, ry, rz, name)  # type: ignore[arg-type]
        theirs = matrix_to_quaternion(euler_to_matrix(rx, ry, rz, convention))
        assert quaternion_error(ours, theirs) < 1e-9, (rx, ry, rz)
        assert math.isclose(math.sqrt(sum(c * c for c in ours)), 1.0, abs_tol=1e-12)
        assert ours[0] >= 0.0


@pytest.mark.parametrize("name", ["xyz_fixed", "zyx_fixed"])
def test_known_rotations(name: str) -> None:
    half = math.sqrt(0.5)
    assert euler_to_quaternion(0, 0, 0, name) == pytest.approx((1, 0, 0, 0))  # type: ignore[arg-type]
    assert euler_to_quaternion(90, 0, 0, name) == pytest.approx((half, half, 0, 0))  # type: ignore[arg-type]
    assert euler_to_quaternion(0, 90, 0, name) == pytest.approx((half, 0, half, 0))  # type: ignore[arg-type]
    assert euler_to_quaternion(0, 0, 90, name) == pytest.approx((half, 0, 0, half))  # type: ignore[arg-type]
    assert euler_to_quaternion(0, 0, 360, name) == pytest.approx((1, 0, 0, 0), abs=1e-12)  # type: ignore[arg-type]


def test_the_two_conventions_differ_for_a_general_rotation() -> None:
    a = euler_to_quaternion(30, 40, 50, "xyz_fixed")
    b = euler_to_quaternion(30, 40, 50, "zyx_fixed")
    assert quaternion_error(a, b) > 0.01


def test_quaternion_error() -> None:
    assert quaternion_error((1, 0, 0, 0), (1, 0, 0, 0)) == 0.0
    assert quaternion_error((0.5, 0.5, 0.5, 0.5), (-0.5, -0.5, -0.5, -0.5)) == pytest.approx(0.0)
    assert quaternion_error((2, 0, 0, 0), (1, 0, 0, 0)) == pytest.approx(0.0)  # normalised first
    assert quaternion_error((1, 0, 0, 0), (0, 1, 0, 0)) == pytest.approx(math.sqrt(2.0))
    assert quaternion_error((1, 0, 0, 0), (0.999, 0.0447, 0, 0)) == pytest.approx(
        math.hypot(1 - 0.999 / math.hypot(0.999, 0.0447), 0.0447 / math.hypot(0.999, 0.0447)),
        abs=1e-9,
    )


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ((0, 0, 0, 0), (1, 0, 0, 0)),
        ((1, 0, 0, 0), (0, 0, 0, 0)),
        ((1, 0, 0), (1, 0, 0, 0)),
        ((1, 0, 0, 0, 0), (1, 0, 0, 0)),
        ((math.nan, 0, 0, 0), (1, 0, 0, 0)),
        ((1, 0, 0, 0), (math.inf, 0, 0, 0)),
    ],
)
def test_quaternion_error_rejects_bad_input(a: tuple[float, ...], b: tuple[float, ...]) -> None:
    with pytest.raises(ValueError, match=r"."):
        quaternion_error(a, b)


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        (10, 350, 20),
        (350, 10, -20),
        (0, 0, 0),
        (180, 0, 180),
        (-180, 0, 180),
        (0, 180, 180),
        (0, -180, 180),
        (179, -179, -2),
        (-179, 179, 2),
        (720, 0, 0),
        (-10, 10, -20),
        (90.5, 90.25, 0.25),
    ],
)
def test_wrapped_difference(a: float, b: float, expected: float) -> None:
    assert wrapped_difference_deg(a, b) == pytest.approx(expected, abs=1e-9)


def test_wrapped_difference_stays_in_range_and_is_congruent() -> None:
    rng = np.random.default_rng(3)
    for a, b in rng.uniform(-1000.0, 1000.0, (2000, 2)):
        d = wrapped_difference_deg(float(a), float(b))
        assert -180.0 < d <= 180.0
        k = (a - b - d) / 360.0
        assert abs(k - round(k)) < 1e-9
