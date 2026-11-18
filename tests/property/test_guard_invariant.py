"""I1 and I2 of motion.md 19 for the guard itself (T5.2 acceptance 2; M5 section 10.2).

For any generator output (including NaN and infinities), measured position, previous target,
window and limits, ``apply_guard`` either aborts with nothing to send (ruling 41) or returns a
target that is within the window of the measured position (capped at 10 deg) and obeys the limit
rule against the previous target; ``violated`` is false exactly when the input already was. The
same holds over a sequence of ticks fed by an adversarial generator, each target becoming the
next tick's previous target.

The loop-driven half drives ``MotionLoop.tick`` with random scripts (``tests/looputil.py``) and
checks every ``ServoJ`` the sink received, also with the profile replaced by an adversarial one;
the checker itself is shown to report a target outside the window or against the limit rule.
"""

from __future__ import annotations

import math
from typing import Any, ClassVar

from hypothesis import assume, given, settings
from hypothesis import strategies as st

from backend.control.profile import ProfileState
from backend.safety.guard import GUARD_CEILING_DEG, apply_guard
from backend.safety.limits import JointLimits, step_allowed
from tests.looputil import LIMITS, Event, StartSpec, check_outcome, run_script, scripts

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


# -- the loop-driven half: every ServoJ the sink receives from MotionLoop.tick ---------------------


@settings(max_examples=120)
@given(script=scripts())
def test_every_servoj_the_loop_sends_is_in_the_window_and_obeys_the_limit_rule(script) -> None:
    # Random starts, heartbeats, ends, gate failures, stale and missing samples, measured
    # positions that jump (up to 12 deg, beyond the window), error replies, a lost link, loop
    # stalls and clock jitter. I1 and I2 (with I4, I5 and I7) on everything the sink was given.
    outcome = run_script(script)
    problems = check_outcome(outcome)
    assert problems == [], problems[:5]


@st.composite
def near_limit_starts(draw: st.DrawFn) -> tuple[float, ...]:
    """Arms at, near or beyond a soft limit (lock-in and limit-rule cases)."""
    q = []
    for j in range(6):
        lo, hi = LIMITS.soft_lower(j), LIMITS.soft_upper(j)
        where = draw(st.sampled_from(["inside", "near_lo", "near_hi", "below", "above"]))
        if where == "inside":
            q.append(draw(st.floats(-60.0, 60.0)))
        elif where == "near_lo":
            q.append(lo + draw(st.floats(0.0, 3.0)))
        elif where == "near_hi":
            q.append(hi - draw(st.floats(0.0, 3.0)))
        elif where == "below":
            q.append(lo - draw(st.floats(0.01, 8.0)))
        else:
            q.append(hi + draw(st.floats(0.01, 8.0)))
    return tuple(q)


@settings(max_examples=80)
@given(q0=near_limit_starts(), script=scripts(plans=False, disruptions=("offset", "end_mine")))
def test_near_and_beyond_the_soft_limits_every_servoj_obeys_the_limit_rule(q0, script) -> None:
    outcome = run_script(script, q0=q0)
    assert check_outcome(outcome) == []


class AdversarialProfile:
    """A generator gone wrong: ``s`` anywhere (beyond the path, backwards, NaN, infinite)."""

    script: ClassVar[list[float]] = []

    def __init__(self, length: float, limits: Any) -> None:  # noqa: ARG002
        self.length = length
        self.i = 0
        self._stopping = False
        self.frozen = False

    def step(self) -> ProfileState:
        if self.frozen:
            return ProfileState(s=0.0, v=0.0, a=0.0, finished=True)
        s = self.script[self.i % len(self.script)]
        self.i += 1
        return ProfileState(s=s * self.length, v=1.0, a=0.0, finished=False)

    def begin_stop(self) -> None:
        self._stopping = True

    def freeze(self) -> None:
        self.frozen = True

    @property
    def stopping(self) -> bool:
        return self._stopping

    @property
    def error(self) -> str | None:
        return None


adversarial_s = st.one_of(
    st.floats(-2.0, 3.0), st.sampled_from([math.nan, math.inf, -math.inf, 0.0, 1.0, 1e9])
)


@settings(max_examples=80)
@given(
    s_script=st.lists(adversarial_s, min_size=1, max_size=40),
    q0=near_limit_starts(),
    script=scripts(disruptions=("offset", "end_mine", "stall", "jitter"), max_blocks=3),
)
def test_with_an_adversarial_profile_every_servoj_is_still_safe(s_script, q0, script) -> None:
    class Profile(AdversarialProfile):
        pass

    Profile.script = s_script
    outcome = run_script(script, q0=q0, profile_factory=Profile)
    problems = [p for p in check_outcome(outcome) if p.startswith(("I1", "I2", "I4"))]
    assert problems == [], problems[:5]


# -- the checker can fail --------------------------------------------------------------------------


def _clean_outcome() -> Any:
    script = [Event(start=StartSpec(kind="jog", joint=2, fraction=1.0))] + [
        Event(heartbeat_age_ms=0.0) for _ in range(30)
    ]
    outcome = run_script(script, tail=60)
    assert check_outcome(outcome) == []
    assert len(outcome.rig.sends) > 20
    return outcome


def test_the_checker_reports_a_target_outside_the_window() -> None:
    outcome = _clean_outcome()
    entry = outcome.rig.log[10]
    q = list(entry.sent[0])
    q[4] += outcome.windows[10][4] + 0.01
    entry.sent[0] = tuple(q)
    problems = check_outcome(outcome)
    assert any(p.startswith("I1") for p in problems), problems


def test_the_checker_reports_a_target_that_breaks_the_limit_rule() -> None:
    outcome = _clean_outcome()
    # A narrower limit makes the arm's joint 6 lie inside, then a target 0.5 deg beyond it.
    rig = outcome.rig
    hi = rig.log[12].sample.q_actual_deg[5] + 0.2 + rig.limits.margin_deg
    rig.limits = JointLimits(
        lower_deg=rig.limits.lower_deg,
        upper_deg=(*rig.limits.upper_deg[:5], hi),
        margin_deg=rig.limits.margin_deg,
    )
    q = list(rig.log[12].sent[0])
    q[5] += 0.7
    rig.log[12].sent[0] = tuple(q)
    problems = check_outcome(outcome)
    assert any(p.startswith("I2") for p in problems), problems
