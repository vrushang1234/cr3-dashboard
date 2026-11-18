"""T5.2 acceptance (1) and (5) for ``backend/safety/limits.py``: soft limits, violation, the limit
rule, the nearest allowed angle and the jog goal (motion.md 8.1; PLAN.md item 13).

Written from the specification only. The limit rule is checked against a model written here:
after a previous target ``x`` the allowed targets of a joint are exactly the interval
``[soft_lower - v, soft_upper + v]`` with ``v = violation(x)``.
"""

from __future__ import annotations

import math
import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from backend.safety.limits import (
    JOG_MIN_TRAVEL_DEG,
    JOINT_COUNT,
    JointLimits,
    check_joint,
    jog_goal,
    joints_tuple,
    nearest_allowed,
    step_allowed,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
NAN = math.nan
INF = math.inf
NON_FINITE = (NAN, INF, -INF)

# Every joint different, so that an index mix-up shows.
LOWER = (-170.0, -120.0, -150.0, -175.0, -100.0, -360.0)
UPPER = (171.0, 125.0, 152.0, 176.0, 101.0, 361.0)
MARGIN = 2.0


def limits(margin: float = MARGIN) -> JointLimits:
    return JointLimits(lower_deg=LOWER, upper_deg=UPPER, margin_deg=margin)


def model_violation(lim: JointLimits, j: int, x: float) -> float:
    lo = lim.lower_deg[j] + lim.margin_deg
    hi = lim.upper_deg[j] - lim.margin_deg
    return max(0.0, lo - x, x - hi)


# -- constants -------------------------------------------------------------------------------------


def test_constants() -> None:
    assert JOG_MIN_TRAVEL_DEG == 0.05
    assert JOINT_COUNT == 6


# -- JointLimits ---------------------------------------------------------------------------------


def test_soft_limits_are_the_configured_limits_less_the_margin_per_joint() -> None:
    lim = limits()
    for j in range(6):
        assert lim.soft_lower(j) == LOWER[j] + MARGIN
        assert lim.soft_upper(j) == UPPER[j] - MARGIN


def test_zero_margin_is_allowed_and_the_soft_limits_are_the_limits() -> None:
    lim = limits(0.0)
    assert [lim.soft_lower(j) for j in range(6)] == list(LOWER)
    assert [lim.soft_upper(j) for j in range(6)] == list(UPPER)


@pytest.mark.parametrize(
    ("lower", "upper", "margin"),
    [
        (LOWER[:5], UPPER, MARGIN),  # five lower limits
        (LOWER, (*UPPER, 10.0), MARGIN),  # seven upper limits
        ((NAN, *LOWER[1:]), UPPER, MARGIN),
        (LOWER, (*UPPER[:5], INF), MARGIN),
        ((*LOWER[:2], -INF, *LOWER[3:]), UPPER, MARGIN),
        ((*LOWER[:3], 10.0, *LOWER[4:]), (*UPPER[:3], 10.0, *UPPER[4:]), MARGIN),  # lower == upper
        ((*LOWER[:4], 20.0, LOWER[5]), (*UPPER[:4], 10.0, UPPER[5]), MARGIN),  # lower > upper
        (LOWER, UPPER, -0.001),
        (LOWER, UPPER, NAN),
        (LOWER, UPPER, INF),
    ],
)
def test_joint_limits_refuse_malformed_values(
    lower: tuple[float, ...], upper: tuple[float, ...], margin: float
) -> None:
    with pytest.raises(ValueError, match=r"."):
        JointLimits(lower_deg=lower, upper_deg=upper, margin_deg=margin)  # type: ignore[arg-type]


@pytest.mark.parametrize("joint", [-1, 6, 7, -6])
def test_joint_index_outside_0_to_5_is_refused_everywhere(joint: int) -> None:
    # -1 must not quietly mean joint 6 (Python's negative indexing).
    lim = limits()
    with pytest.raises(ValueError, match=r"."):
        check_joint(joint)
    for call in (
        lambda: lim.soft_lower(joint),
        lambda: lim.soft_upper(joint),
        lambda: lim.violation(joint, 0.0),
        lambda: step_allowed(lim, joint, 0.0, 0.0),
        lambda: nearest_allowed(lim, joint, 0.0, 0.0),
        lambda: jog_goal(lim, joint, 1, 0.0),
    ):
        with pytest.raises(ValueError, match=r"."):
            call()


def test_check_joint_returns_valid_indices() -> None:
    assert [check_joint(j) for j in range(6)] == [0, 1, 2, 3, 4, 5]


def test_joints_tuple_takes_six_numbers_only() -> None:
    assert joints_tuple("q", [1, 2, 3, 4, 5, 6]) == (1.0, 2.0, 3.0, 4.0, 5.0, 6.0)
    with pytest.raises(ValueError, match=r"."):
        joints_tuple("q", [1, 2, 3, 4, 5])
    with pytest.raises(ValueError, match=r"."):
        joints_tuple("q", [1, 2, 3, 4, 5, 6, 7])
    with pytest.raises(ValueError, match=r"."):
        joints_tuple("q", [1, 2, 3, 4, 5, "6"])  # type: ignore[list-item]


# -- violation -----------------------------------------------------------------------------------


@pytest.mark.parametrize("j", range(6))
def test_violation_literal_values(j: int) -> None:
    lim = limits()
    lo, hi = LOWER[j] + MARGIN, UPPER[j] - MARGIN
    assert lim.violation(j, (lo + hi) / 2) == 0.0
    assert lim.violation(j, lo) == 0.0  # on the soft limit: no violation
    assert lim.violation(j, hi) == 0.0
    assert lim.violation(j, math.nextafter(hi, INF)) > 0.0  # just outside
    assert lim.violation(j, math.nextafter(lo, -INF)) > 0.0
    assert lim.violation(j, hi + 1.5) == pytest.approx(1.5, abs=1e-12)
    assert lim.violation(j, lo - 3.25) == pytest.approx(3.25, abs=1e-12)
    # Inside the margin, outside the soft range: still a violation.
    assert lim.violation(j, UPPER[j] - 0.5) == pytest.approx(1.5, abs=1e-12)


@pytest.mark.parametrize("x", NON_FINITE)
def test_violation_of_a_non_finite_angle_is_infinite(x: float) -> None:
    assert limits().violation(2, x) == INF


# -- the limit rule ------------------------------------------------------------------------------

J = 1  # soft range [-118, 123]
SL, SU = LOWER[J] + MARGIN, UPPER[J] - MARGIN


@pytest.mark.parametrize(
    ("previous", "target", "allowed"),
    [
        (0.0, 100.0, True),  # inside to inside
        (0.0, SU, True),  # onto the soft limit
        (0.0, math.nextafter(SU, INF), False),  # just past it
        (0.0, SL - 1.0, False),
        (SU + 3.0, SU + 2.0, True),  # outside, moving inward
        (SU + 3.0, SU + 3.0, True),  # outside, same violation
        (SU + 3.0, SU + 3.0 + 1e-9, False),  # outside, further outward
        (SU + 3.0, 0.0, True),  # outside to inside
        (SU + 3.0, SL - 2.0, True),  # the far side with a smaller violation (the rule's letter)
        (SU + 3.0, SL - 4.0, False),  # the far side with a larger one
        (SL - 5.0, SL - 4.9, True),
        (SL - 5.0, SL - 5.1, False),
    ],
)
def test_step_allowed_table(previous: float, target: float, allowed: bool) -> None:
    assert step_allowed(limits(), J, previous, target) is allowed


@pytest.mark.parametrize("target", NON_FINITE)
@pytest.mark.parametrize("previous", [0.0, SU + 1000.0, NAN, INF])
def test_a_non_finite_target_is_never_allowed(previous: float, target: float) -> None:
    assert step_allowed(limits(), J, previous, target) is False


@pytest.mark.parametrize("previous", NON_FINITE)
def test_after_a_non_finite_previous_only_the_soft_range_is_allowed(previous: float) -> None:
    lim = limits()
    assert step_allowed(lim, J, previous, 0.0) is True
    assert step_allowed(lim, J, previous, SU) is True
    assert step_allowed(lim, J, previous, SL) is True
    assert step_allowed(lim, J, previous, SU + 0.001) is False
    assert step_allowed(lim, J, previous, SL - 0.001) is False


# -- nearest allowed ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("previous", "target", "expected"),
    [
        (0.0, 50.0, 50.0),  # allowed: itself
        (0.0, SU + 7.0, SU),  # the soft limit on the target's side
        (0.0, SL - 7.0, SL),
        (SU + 3.0, SU + 5.0, SU + 3.0),  # the previous target's own violation level
        (SU + 3.0, SL - 5.0, SL - 3.0),  # ... on the side the target was on
        (SU + 3.0, SU + 1.0, SU + 1.0),  # inward: itself
        (SL - 2.0, SL - 9.0, SL - 2.0),
    ],
)
def test_nearest_allowed_table(previous: float, target: float, expected: float) -> None:
    assert nearest_allowed(limits(), J, previous, target) == pytest.approx(expected, abs=1e-12)


def test_nearest_allowed_returns_an_allowed_target_unchanged_bit_for_bit() -> None:
    target = 12.345678901234567
    assert nearest_allowed(limits(), J, 0.0, target) == target


@pytest.mark.parametrize("previous", [0.0, SU + 4.0, SL - 4.0])
def test_nearest_allowed_of_nan_is_the_previous_target(previous: float) -> None:
    assert nearest_allowed(limits(), J, previous, NAN) == previous


@pytest.mark.parametrize("target", [INF, -INF])
@pytest.mark.parametrize("previous", [0.0, SU + 4.0])
def test_nearest_allowed_of_an_infinite_target_is_finite_and_allowed(
    previous: float, target: float
) -> None:
    # The docstring names "not a number" (NaN) only; for an infinity it is ambiguous whether the
    # answer is the previous target or the bound on that side, so only safety is asserted.
    y = nearest_allowed(limits(), J, previous, target)
    assert math.isfinite(y)
    assert step_allowed(limits(), J, previous, y)


@pytest.mark.parametrize("previous", NON_FINITE)
def test_nearest_allowed_after_a_non_finite_previous_is_inside_the_soft_range(
    previous: float,
) -> None:
    lim = limits()
    assert nearest_allowed(lim, J, previous, SU + 9.0) == SU
    assert nearest_allowed(lim, J, previous, SL - 9.0) == SL
    assert nearest_allowed(lim, J, previous, 5.0) == 5.0
    with pytest.raises(ValueError, match=r"."):
        nearest_allowed(lim, J, previous, NAN)


def test_nearest_allowed_with_no_answer_raises() -> None:
    # Margin so wide that the soft range is empty, and no finite previous target to fall back on.
    lim = JointLimits(lower_deg=(-1.0,) * 6, upper_deg=(1.0,) * 6, margin_deg=5.0)
    with pytest.raises(ValueError, match=r"."):
        nearest_allowed(lim, 0, NAN, 0.0)


finite = st.floats(min_value=-500.0, max_value=500.0, allow_nan=False)
any_angle = st.one_of(finite, st.sampled_from(NON_FINITE))
margins = st.floats(min_value=0.0, max_value=5.0)


@given(margin=margins, j=st.integers(0, 5), previous=finite, target=any_angle)
def test_step_allowed_and_nearest_allowed_match_the_interval_model(
    margin: float, j: int, previous: float, target: float
) -> None:
    lim = limits(margin)
    v = model_violation(lim, j, previous)
    lo = lim.soft_lower(j) - v
    hi = lim.soft_upper(j) + v
    if math.isfinite(target):
        inside = lo <= target <= hi
        # Exactly on a bound the model's own rounding can differ by one ulp; skip that edge.
        if abs(target - lo) > 1e-9 and abs(target - hi) > 1e-9:
            assert step_allowed(lim, j, previous, target) is inside
    else:
        assert step_allowed(lim, j, previous, target) is False
    y = nearest_allowed(lim, j, previous, target)
    assert math.isfinite(y)
    assert step_allowed(lim, j, previous, y)
    if math.isnan(target):
        assert y == previous
    elif math.isfinite(target):
        assert y == pytest.approx(min(hi, max(lo, target)), abs=1e-9)


@given(margin=margins, j=st.integers(0, 5), x=any_angle)
def test_violation_matches_the_formula(margin: float, j: int, x: float) -> None:
    lim = limits(margin)
    if math.isfinite(x):
        assert lim.violation(j, x) == pytest.approx(model_violation(lim, j, x), abs=1e-12)
        assert lim.violation(j, x) >= 0.0
    else:
        assert lim.violation(j, x) == INF


# -- jog goal --------------------------------------------------------------------------------------


@pytest.mark.parametrize("j", range(6))
def test_jog_goal_is_the_soft_limit_in_the_direction(j: int) -> None:
    lim = limits()
    middle = (LOWER[j] + UPPER[j]) / 2
    assert jog_goal(lim, j, +1, middle) == UPPER[j] - MARGIN
    assert jog_goal(lim, j, -1, middle) == LOWER[j] + MARGIN


def test_jog_goal_room_boundary_is_exact() -> None:
    # Soft upper limit 0.05 and measured 0.0: the room is exactly JOG_MIN_TRAVEL_DEG (no rounding).
    lim = JointLimits(lower_deg=(-10.0,) * 6, upper_deg=(0.05,) * 6, margin_deg=0.0)
    assert JOG_MIN_TRAVEL_DEG == 0.05 - 0.0
    assert jog_goal(lim, 3, +1, 0.0) == 0.05
    just_less = 1e-17
    assert 0.05 - just_less < JOG_MIN_TRAVEL_DEG  # precondition: the room is just below
    assert jog_goal(lim, 3, +1, just_less) is None
    # The same on the lower side.
    lim = JointLimits(lower_deg=(-0.05,) * 6, upper_deg=(10.0,) * 6, margin_deg=0.0)
    assert jog_goal(lim, 0, -1, 0.0) == -0.05
    assert jog_goal(lim, 0, -1, -just_less) is None


def test_jog_goal_at_or_beyond_the_limit_in_that_direction_is_none() -> None:
    lim = limits()
    assert jog_goal(lim, J, +1, SU) is None
    assert jog_goal(lim, J, +1, SU + 5.0) is None
    assert jog_goal(lim, J, -1, SL) is None
    assert jog_goal(lim, J, -1, SL - 5.0) is None
    assert jog_goal(lim, J, +1, SU - 0.02) is None


def test_jog_goal_from_outside_inward_is_the_far_soft_limit() -> None:
    lim = limits()
    assert jog_goal(lim, J, -1, SU + 5.0) == SL
    assert jog_goal(lim, J, +1, SL - 5.0) == SU
    # Even beyond the configured limit itself (limits narrowed after the arm was placed).
    assert jog_goal(lim, J, -1, UPPER[J] + 30.0) == SL


@pytest.mark.parametrize("measured", NON_FINITE)
@pytest.mark.parametrize("direction", [+1, -1])
def test_jog_goal_of_a_non_finite_measured_angle_is_none(direction: int, measured: float) -> None:
    assert jog_goal(limits(), J, direction, measured) is None


@pytest.mark.parametrize("direction", [0, 2, -2])
def test_jog_goal_with_a_bad_direction_never_gives_a_goal(direction: int) -> None:
    # The specification names +1 and -1 only; whether another value raises or answers None is
    # not stated, but it must never yield a target.
    try:
        result = jog_goal(limits(), J, direction, 0.0)
    except ValueError:
        return
    assert result is None


@given(
    margin=margins,
    j=st.integers(0, 5),
    measured=st.floats(min_value=-600.0, max_value=600.0),
    direction=st.sampled_from([1, -1]),
)
def test_jog_goal_matches_the_model(margin: float, j: int, measured: float, direction: int) -> None:
    lim = limits(margin)
    goal = lim.soft_upper(j) if direction > 0 else lim.soft_lower(j)
    room = (goal - measured) * direction
    result = jog_goal(lim, j, direction, measured)
    if room < JOG_MIN_TRAVEL_DEG:
        assert result is None
    else:
        assert result == goal


# -- standard library only (acceptance 5) ---------------------------------------------------------

SCRIPT = """
import importlib, sys
sys.path.insert(0, {root!r})
for name in {modules!r}:
    importlib.import_module(name)
files = {{getattr(m, "__file__", None) or "" for m in sys.modules.values()}}
bad = sorted(f for f in files if "site-packages" in f or "dist-packages" in f)
print("LOADED_FROM_SITE_PACKAGES=" + repr(bad))
"""


def test_the_safety_modules_import_with_the_standard_library_alone() -> None:
    modules = [
        "backend.safety.limits",
        "backend.safety.gate",
        "backend.safety.guard",
        "backend.safety.speed",
        "backend.safety.monitors",
    ]
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c", SCRIPT.format(root=str(REPO_ROOT), modules=modules)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "LOADED_FROM_SITE_PACKAGES=[]" in result.stdout
