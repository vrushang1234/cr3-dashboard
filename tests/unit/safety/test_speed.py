"""T5.2 acceptance (1) for ``backend/safety/speed.py``: lever arms, jog caps and the tool-travel
bound of motion.md 9, with literal numbers (the jog caps 14.9, 14.9, 18, 18, 18, 18) and a
property test of the jog consequence of 9.2 (I3: ``jog_cap[j] * lever[j] * pi/180 <= Vt``)."""

from __future__ import annotations

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from backend.safety.speed import (
    JOINT_SPEED_CEILING_DEG_S,
    TOOL_SPEED_CEILING_MM_S,
    jog_caps_deg_s,
    lever_arms_mm,
    tool_travel_bound_mm,
)

CR3_LEVER_BASE_MM = (758.4, 758.4, 484.4, 221.0, 105.0, 0.0)  # motion.md 2
RAD = math.pi / 180.0
NON_FINITE = (math.nan, math.inf, -math.inf)


def test_ceilings() -> None:
    assert JOINT_SPEED_CEILING_DEG_S == 36.0
    assert TOOL_SPEED_CEILING_MM_S == 250.0


# -- lever arms ----------------------------------------------------------------------------------


def test_lever_arms_add_the_reach_when_it_is_the_larger_extent() -> None:
    lever = lever_arms_mm(CR3_LEVER_BASE_MM, tool_offset_mm=0.0, reach_mm=200.0)
    assert lever == pytest.approx((958.4, 958.4, 684.4, 421.0, 305.0, 200.0), abs=1e-12)


def test_lever_arms_add_the_tool_offset_when_it_is_the_larger_extent() -> None:
    lever = lever_arms_mm(CR3_LEVER_BASE_MM, tool_offset_mm=250.0, reach_mm=200.0)
    assert lever == pytest.approx(tuple(b + 250.0 for b in CR3_LEVER_BASE_MM), abs=1e-12)


def test_lever_arms_take_the_larger_extent_not_the_sum() -> None:
    lever = lever_arms_mm(CR3_LEVER_BASE_MM, tool_offset_mm=150.0, reach_mm=150.0)
    assert lever[5] == pytest.approx(150.0)


def test_lever_arms_with_no_end_effector() -> None:
    assert lever_arms_mm(CR3_LEVER_BASE_MM, tool_offset_mm=0.0, reach_mm=0.0) == pytest.approx(
        CR3_LEVER_BASE_MM
    )


@pytest.mark.parametrize("bad", NON_FINITE)
def test_lever_arms_refuse_non_finite_inputs(bad: float) -> None:
    with pytest.raises(ValueError, match=r"."):
        lever_arms_mm(CR3_LEVER_BASE_MM, tool_offset_mm=bad, reach_mm=200.0)
    with pytest.raises(ValueError, match=r"."):
        lever_arms_mm(CR3_LEVER_BASE_MM, tool_offset_mm=0.0, reach_mm=bad)
    with pytest.raises(ValueError, match=r"."):
        lever_arms_mm((*CR3_LEVER_BASE_MM[:5], bad), tool_offset_mm=0.0, reach_mm=200.0)


def test_lever_arms_refuse_a_wrong_joint_count() -> None:
    with pytest.raises(ValueError, match=r"."):
        lever_arms_mm(CR3_LEVER_BASE_MM[:5], tool_offset_mm=0.0, reach_mm=200.0)  # type: ignore[arg-type]


# -- jog caps --------------------------------------------------------------------------------------


def test_default_jog_caps_are_the_documented_numbers() -> None:
    lever = lever_arms_mm(CR3_LEVER_BASE_MM, tool_offset_mm=0.0, reach_mm=200.0)
    caps = jog_caps_deg_s(18.0, 250.0, lever)
    assert [round(c, 1) for c in caps] == [14.9, 14.9, 18.0, 18.0, 18.0, 18.0]
    assert caps[0] == pytest.approx(250.0 / (958.4 * RAD), rel=1e-12)
    assert caps[1] == pytest.approx(250.0 / (958.4 * RAD), rel=1e-12)
    for j in range(2, 6):
        assert caps[j] == 18.0


def test_jog_cap_formula_when_the_tool_term_binds_on_every_joint() -> None:
    lever = (1000.0, 2000.0, 3000.0, 4000.0, 5000.0, 6000.0)
    caps = jog_caps_deg_s(36.0, 100.0, lever)
    for j in range(6):
        assert caps[j] == pytest.approx(100.0 / (lever[j] * RAD), rel=1e-12)


def test_a_joint_with_zero_lever_gets_the_joint_cap() -> None:
    caps = jog_caps_deg_s(20.0, 250.0, (958.4, 958.4, 684.4, 421.0, 305.0, 0.0))
    assert caps[5] == 20.0


def test_caps_above_the_ceilings_are_clamped() -> None:
    # BOARD.md ruling 45: caps are clamped to their ceilings.
    lever = (0.0, 0.0, 0.0, 0.0, 0.0, 10_000.0)
    caps = jog_caps_deg_s(100.0, 1000.0, lever)
    assert caps[0] == JOINT_SPEED_CEILING_DEG_S
    assert caps[5] == pytest.approx(TOOL_SPEED_CEILING_MM_S / (10_000.0 * RAD), rel=1e-12)


@pytest.mark.parametrize("bad", NON_FINITE)
def test_jog_caps_refuse_non_finite_inputs(bad: float) -> None:
    lever = lever_arms_mm(CR3_LEVER_BASE_MM, tool_offset_mm=0.0, reach_mm=200.0)
    with pytest.raises(ValueError, match=r"."):
        jog_caps_deg_s(bad, 250.0, lever)
    with pytest.raises(ValueError, match=r"."):
        jog_caps_deg_s(18.0, bad, lever)
    with pytest.raises(ValueError, match=r"."):
        jog_caps_deg_s(18.0, 250.0, (*lever[:3], bad, *lever[4:]))


def test_a_tiny_lever_arm_gets_the_joint_cap() -> None:
    # A positive lever arm so small that lever * pi/180 underflows to zero: the tool term is
    # unbounded, so the cap is Vcap (as for a zero lever arm), never an exception.
    caps = jog_caps_deg_s(18.0, 250.0, (0.0, 0.0, 0.0, 0.0, 0.0, 5e-324))
    assert caps[5] == 18.0


# Lever arms are 0 or at least 1 um here; the subnormal case has its own test above.
lever_mm = st.one_of(st.just(0.0), st.floats(min_value=1e-3, max_value=5000.0))


@given(
    joint_cap=st.floats(min_value=0.01, max_value=200.0),
    tool_cap=st.floats(min_value=0.01, max_value=2000.0),
    lever=st.tuples(*[lever_mm] * 6),
    fraction=st.floats(min_value=0.05, max_value=1.0),
)
def test_a_jog_never_exceeds_either_cap(
    joint_cap: float, tool_cap: float, lever: tuple[float, ...], fraction: float
) -> None:
    caps = jog_caps_deg_s(joint_cap, tool_cap, lever)  # type: ignore[arg-type]
    vcap = min(joint_cap, JOINT_SPEED_CEILING_DEG_S)
    vt = min(tool_cap, TOOL_SPEED_CEILING_MM_S)
    for j in range(6):
        assert 0.0 < caps[j] <= vcap
        # I3 for a jog: f * jog_cap * lever * pi/180 <= f * Vt.
        assert fraction * caps[j] * lever[j] * RAD <= fraction * vt * (1 + 1e-12)
        # And the cap is the larger of the two limits it may take, not something smaller.
        tool_term = vt / (lever[j] * RAD) if lever[j] > 0 else math.inf
        assert caps[j] == pytest.approx(min(vcap, tool_term), rel=1e-12)


# -- tool travel bound ---------------------------------------------------------------------------


def test_tool_travel_bound_literal() -> None:
    lever = (958.4, 958.4, 684.4, 421.0, 305.0, 200.0)
    assert tool_travel_bound_mm((1.0, 0, 0, 0, 0, 0), lever) == pytest.approx(958.4 * RAD)
    delta = (1.0, -2.0, 0.5, -0.25, 0.0, 3.0)
    expected = sum(abs(d) * lv for d, lv in zip(delta, lever, strict=True)) * RAD
    assert tool_travel_bound_mm(delta, lever) == pytest.approx(expected, rel=1e-12)


def test_tool_travel_bound_uses_absolute_changes() -> None:
    lever = (100.0,) * 6
    up = tool_travel_bound_mm((1.0, 1.0, 0, 0, 0, 0), lever)
    mixed = tool_travel_bound_mm((1.0, -1.0, 0, 0, 0, 0), lever)
    assert up == mixed == pytest.approx(200.0 * RAD)


def test_tool_travel_bound_of_no_motion_is_zero() -> None:
    assert tool_travel_bound_mm((0.0,) * 6, (958.4,) * 6) == 0.0


@pytest.mark.parametrize("bad", NON_FINITE)
def test_tool_travel_bound_refuses_non_finite_inputs(bad: float) -> None:
    with pytest.raises(ValueError, match=r"."):
        tool_travel_bound_mm((bad, 0, 0, 0, 0, 0), (100.0,) * 6)
    with pytest.raises(ValueError, match=r"."):
        tool_travel_bound_mm((1.0,) * 6, (100.0, 100.0, bad, 100.0, 100.0, 100.0))


def test_tool_travel_bound_refuses_a_wrong_joint_count() -> None:
    with pytest.raises(ValueError, match=r"."):
        tool_travel_bound_mm((1.0,) * 5, (100.0,) * 6)
    with pytest.raises(ValueError, match=r"."):
        tool_travel_bound_mm((1.0,) * 7, (100.0,) * 6)
