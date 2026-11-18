"""I1 and I2 of motion.md 19 for the guard itself (T5.2 acceptance 2; M5 section 10.2).

For any generator output (including NaN and infinities), measured position, previous target,
window and limits, ``apply_guard`` either aborts with nothing to send (ruling 41) or returns a
target that is within the window of the measured position (capped at 10 deg) and obeys the limit
rule against the previous target; ``violated`` is false exactly when the input already was. The
same holds over a sequence of ticks fed by an adversarial generator, each target becoming the
next tick's previous target.

The loop-driven half of ``test_guard_invariant`` (every ``ServoJ`` the sink receives from
``MotionLoop.tick``) needs T5.7 and is added with it.
"""

from __future__ import annotations

import math

from hypothesis import assume, given
from hypothesis import strategies as st

from backend.safety.guard import GUARD_CEILING_DEG, apply_guard
from backend.safety.limits import JointLimits, step_allowed

TOL = 1e-9

finite = st.floats(min_value=-400.0, max_value=400.0, allow_nan=False)
generated_angle = st.one_of(
    finite, st.sampled_from([math.nan, math.inf, -math.inf]), st.floats(-1e6, 1e6)
)
window = st.floats(min_value=0.0, max_value=30.0)


@st.composite
def joint_limits(draw: st.DrawFn) -> JointLimits:
    lower = []
    upper = []
    for _ in range(6):
        lo = draw(st.floats(min_value=-360.0, max_value=300.0))
        span = draw(st.floats(min_value=0.5, max_value=400.0))
        lower.append(lo)
        upper.append(lo + span)
    margin = draw(st.floats(min_value=0.0, max_value=5.0))
    return JointLimits(lower_deg=tuple(lower), upper_deg=tuple(upper), margin_deg=margin)  # type: ignore[arg-type]


def model_interval(lim: JointLimits, j: int, m: float, w: float, p: float) -> tuple[float, float]:
    w = min(w, GUARD_CEILING_DEG)
    v = lim.violation(j, p)
    return max(m - w, lim.soft_lower(j) - v), min(m + w, lim.soft_upper(j) + v)


def check_target(
    lim: JointLimits,
    g: tuple[float, ...],
    m: tuple[float, ...],
    p: tuple[float, ...],
    w: tuple[float, ...],
) -> tuple[float, ...] | None:
    result = apply_guard(g, measured_deg=m, previous_sent_deg=p, window_deg=w, limits=lim)
    intervals = [model_interval(lim, j, m[j], w[j], p[j]) for j in range(6)]
    empty = [j for j, (lo, hi) in enumerate(intervals) if lo > hi + TOL]
    edge = any(abs(lo - hi) <= TOL for lo, hi in intervals)
    if result.abort:
        assert result.target_deg is None
        assert result.reason == "no_allowed_target"
        assert empty or edge, (intervals, result)
        return None
    assert not empty, (intervals, result)
    target = result.target_deg
    assert target is not None
    unchanged = True
    for j in range(6):
        y = target[j]
        assert math.isfinite(y)
        # I1: within the window (never wider than the ceiling) of the measured position.
        assert abs(y - m[j]) <= min(w[j], GUARD_CEILING_DEG) + TOL
        # I2: the limit rule against the previous target.
        lo, hi = intervals[j]
        assert lo - TOL <= y <= hi + TOL
        assert (
            step_allowed(lim, j, p[j], y)
            or abs(y - lim.soft_upper(j)) < TOL
            or (abs(y - lim.soft_lower(j)) < TOL)
        )
        gj = g[j]
        if math.isfinite(gj):
            # The model: the generated value clamped to W ∩ A.
            assert abs(y - min(hi, max(lo, gj))) <= TOL
            inside = lo + TOL < gj < hi - TOL
            outside = gj < lo - TOL or gj > hi + TOL
            if inside:
                assert y == gj
            if outside:
                unchanged = False
        else:
            unchanged = False
            if math.isnan(gj):
                # Ruling 41: replaced by the previous target, clamped and limited.
                assert abs(y - min(hi, max(lo, p[j]))) <= TOL
    if not unchanged:
        assert result.violated is True
        assert result.joint is not None
    elif all(intervals[j][0] + TOL < g[j] < intervals[j][1] - TOL for j in range(6)):
        assert result.violated is False
        assert result.joint is None
        assert target == tuple(g)
    return target


@given(
    lim=joint_limits(),
    g=st.tuples(*[generated_angle] * 6),
    m=st.tuples(*[finite] * 6),
    p=st.tuples(*[finite] * 6),
    w=st.tuples(*[window] * 6),
)
def test_every_guard_result_is_in_the_window_and_obeys_the_limit_rule(lim, g, m, p, w) -> None:
    check_target(lim, g, m, p, w)


@given(
    lim=joint_limits(),
    g=st.tuples(*[generated_angle] * 6),
    share=st.tuples(*[st.floats(-0.999, 0.999)] * 6),
    w=st.tuples(*[window] * 6),
    data=st.data(),
)
def test_with_the_arm_near_its_previous_target_the_guard_never_aborts(
    lim, g, share, w, data
) -> None:
    # The arm measured within the window of the previous target: W ∩ A then always holds the
    # previous target (which is allowed after itself), so there is always something to send.
    p = tuple(
        data.draw(st.floats(lim.soft_lower(j) - 5.0, lim.soft_upper(j) + 5.0)) for j in range(6)
    )
    m = tuple(p[j] + share[j] * min(w[j], GUARD_CEILING_DEG) for j in range(6))
    assume(all(abs(m[j] - p[j]) < min(w[j], GUARD_CEILING_DEG) for j in range(6)))
    result = apply_guard(g, measured_deg=m, previous_sent_deg=p, window_deg=w, limits=lim)
    assert not result.abort
    check_target(lim, g, m, p, w)


@given(
    lim=joint_limits(),
    start=st.data(),
    ticks=st.lists(
        st.tuples(
            st.tuples(*[generated_angle] * 6),  # adversarial generator output
            st.tuples(*[st.floats(-1.0, 1.0)] * 6),  # how far the arm lags or overshoots
        ),
        min_size=1,
        max_size=60,
    ),
    w=st.tuples(*[st.floats(min_value=0.5, max_value=12.0)] * 6),
)
def test_over_a_stream_with_an_adversarial_generator_every_target_is_safe(
    lim, start, ticks, w
) -> None:
    # The first target follows the measured position (motion.md 8.1); each sent target becomes
    # the next previous target; the arm follows the targets with an error.
    measured = tuple(
        start.draw(st.floats(lim.soft_lower(j) - 20.0, lim.soft_upper(j) + 20.0)) for j in range(6)
    )
    previous = measured
    for generated, error in ticks:
        target = check_target(lim, generated, measured, previous, w)
        if target is None:
            return
        for j in range(6):
            assert step_allowed(lim, j, previous[j], target[j]) or (
                abs(target[j] - lim.soft_upper(j)) < TOL or abs(target[j] - lim.soft_lower(j)) < TOL
            )
        previous = target
        measured = tuple(target[j] + error[j] for j in range(6))
