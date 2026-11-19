"""The Phase 3 review's rulings on the loop, driven tick by tick (``tests/looputil.py``).

- Rulings 91 and 104(a): the guard bounds the step between consecutive targets by the robot's
  joint speed cap x tick x 1.05; a larger step is not sent (``guard_violation``, detail ``step``
  with the limit and the excess); a step just inside is sent; the first target may differ from
  the anchor by the start tolerance even at a cap of 1 deg/s; no legitimate jog or planned path
  ever trips the bound (property test).
- Ruling 90: a repeated feedback packet never counts as another still tick.
- Ruling 92 (A15): a heartbeat whose effective time lies in the future is taken as now, so it
  cannot keep a motion alive beyond the timeout.

Black box: the loop's public ``MotionLoop`` interface, a recording sink, a scripted host.
"""

from __future__ import annotations

import itertools
import math

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from backend.control.loop import START_TOL_DEG, plan_start_refusal
from backend.control.path import JointPath, PathLimits
from backend.control.profile import ProfileState
from backend.safety.guard import Thresholds
from backend.safety.monitors import REST_TICKS
from tests.looputil import (
    HOME,
    LIMITS,
    MS,
    PERIOD_S,
    Rig,
    line_path,
)

FACTOR = 1.05  # ruling 91


def bound_deg(cap_deg_s: float) -> float:
    return cap_deg_s * PERIOD_S * FACTOR


class StepProfile:
    """A generator whose path position advances by ``steps[i]`` on its i-th tick (then holds),
    finishing when the script runs out; the stop request only freezes it."""

    def __init__(self, length: float, limits: PathLimits, steps: list[float]) -> None:  # noqa: ARG002
        self.length = length
        self.steps = list(steps)
        self.i = 0
        self.s = 0.0
        self._stopping = False

    def step(self) -> ProfileState:
        if self._stopping or self.i >= len(self.steps):
            return ProfileState(s=self.s, v=0.0, a=0.0, finished=True)
        self.s += self.steps[self.i]
        self.i += 1
        return ProfileState(s=self.s, v=1.0, a=0.0, finished=self.i >= len(self.steps))

    def begin_stop(self) -> None:
        self._stopping = True

    def freeze(self) -> None:
        self._stopping = True

    @property
    def stopping(self) -> bool:
        return self._stopping

    @property
    def error(self) -> str | None:
        return None


def step_rig(cap_deg_s: float, steps: list[float], *, start_error_deg: float = 0.0) -> Rig:
    """A planned path along J1 whose samples are 1 deg apart, so ``s`` is in degrees of J1."""

    def factory(length: float, limits: PathLimits) -> StepProfile:
        return StepProfile(length, limits, steps)

    rig = Rig(
        thresholds=Thresholds(joint_speed_cap_deg_s=cap_deg_s),
        profile_factory=factory,  # type: ignore[arg-type]
        tau_s=0.03,
    )
    start = list(HOME)
    start[0] += start_error_deg
    rig.plan(line_path(start, (20.0, 0, 0, 0, 0, 0), 20), cap=cap_deg_s, fraction=1.0)
    return rig


# -- rulings 91 and 104(a) ---------------------------------------------------------------------


@pytest.mark.parametrize("cap", [1.0, 18.0, 36.0])
def test_a_step_beyond_the_bound_is_not_sent_and_ends_the_stream_with_the_figures(
    cap: float,
) -> None:
    bound = bound_deg(cap)
    small = bound * 0.5
    rig = step_rig(cap, [small, small, small, bound * 1.3, small])
    rig.run_until_ended(limit=200)
    sent = rig.targets
    assert len(sent) == 3, sent  # the three small steps; the large one is never sent
    assert rig.log[3].sent == []
    assert all(no < 3 for no, _ in rig.sends)
    assert rig.fault_causes == ["guard_violation"]
    tick, _, detail = rig.host.faults[0]
    assert tick == 3
    assert detail["reason"] == "step"
    assert detail["joint"] == 1
    assert detail["step_limit_deg"] == pytest.approx(bound, abs=1e-12)
    assert detail["excess_deg"] == pytest.approx(bound * 0.3, abs=1e-9)
    assert rig.record["end_reason"] == "fault"
    assert rig.record["fault"] == "guard_violation"


@pytest.mark.parametrize("cap", [1.0, 18.0, 36.0])
def test_a_step_just_inside_the_bound_is_sent(cap: float) -> None:
    bound = bound_deg(cap)
    rig = step_rig(cap, [bound * 0.5, bound * 0.999, bound * 0.999, bound * 0.5])
    rig.run_until_ended(limit=400)
    assert rig.fault_causes == []
    assert rig.record["end_reason"] == "arrived"
    targets = [HOME, *rig.targets]
    j1 = [t[0] for t in targets]
    steps = [b - a for a, b in itertools.pairwise(j1)]
    assert max(steps) == pytest.approx(bound * 0.999, abs=1e-6)


@pytest.mark.parametrize(("offset", "admitted"), [(0.09, True), (0.11, False)])
def test_the_first_target_may_differ_from_the_anchor_by_the_start_tolerance_at_a_cap_of_1(
    offset: float, admitted: bool
) -> None:
    """Ruling 104(a): at a joint speed cap of 1 deg/s the step bound is 0.0315 deg, less than the
    0.1 deg start tolerance. A planned path whose first sample is 0.09 deg from the measured
    position runs (its first target is the first sample); 0.11 deg is refused at admission
    (``arm_moved``), as before, and nothing is sent."""
    assert bound_deg(1.0) < START_TOL_DEG, "precondition: the bound is below the tolerance"
    step = bound_deg(1.0) * 0.9
    rig = step_rig(1.0, [0.0, *([step] * 20)], start_error_deg=offset)
    rig.run_until_ended(limit=400)
    if admitted:
        assert rig.fault_causes == [], rig.host.faults
        assert rig.record["end_reason"] == "arrived"
        first = rig.targets[0]
        assert first[0] == pytest.approx(HOME[0] + offset, abs=1e-6)
        assert len(rig.targets) > 20
    else:
        assert rig.targets == []
        assert rig.record["fault"] == "arm_moved"


@settings(max_examples=60)
@given(
    cap=st.sampled_from([1.0, 2.5, 9.0, 18.0, 25.0, 36.0]),
    fraction=st.sampled_from([0.05, 0.1, 0.25, 0.5, 0.75, 1.0]),
    joint=st.integers(0, 5),
    direction=st.sampled_from([1, -1]),
    lever=st.floats(0.3, 1.0),
    hold_ticks=st.integers(1, 60),
)
def test_no_legitimate_jog_ever_trips_the_step_bound(
    cap: float, fraction: float, joint: int, direction: int, lever: float, hold_ticks: int
) -> None:
    """Ruling 91: a jog at any fraction of a joint cap at or below the robot's cap (the core
    lowers a joint's cap for its lever arm, never raises it) runs and stops without a guard
    fault, and every step is within the bound."""
    caps = tuple(cap * (lever if j == joint else 1.0) for j in range(6))
    rig = Rig(thresholds=Thresholds(joint_speed_cap_deg_s=cap))
    rig.jog(joint, direction, fraction=fraction, caps=caps)  # type: ignore[arg-type]
    rig.run(hold_ticks, heartbeat="m1")
    rig.loop.end("m1", "released")
    rig.run_until_ended(limit=2000)
    assert "guard_violation" not in rig.fault_causes, rig.host.faults
    _assert_steps_within(rig, cap)


@settings(max_examples=60)
@given(
    cap=st.sampled_from([1.0, 2.5, 9.0, 18.0, 25.0, 36.0]),
    fraction=st.sampled_from([0.05, 0.1, 0.25, 0.5, 1.0]),
    shape=st.lists(st.floats(-1.0, 1.0), min_size=6, max_size=6),
    segments=st.integers(1, 12),
    start_error=st.sampled_from([0.0, 0.03, -0.05, 0.07]),
    stop_after=st.one_of(st.none(), st.integers(1, 40)),
)
def test_no_legitimate_planned_path_ever_trips_the_step_bound(
    cap: float,
    fraction: float,
    shape: list[float],
    segments: int,
    start_error: float,
    stop_after: int | None,
) -> None:
    """Rulings 91 and 104(a): a planned joint path at a cap at or below the robot's, starting
    inside the start tolerance from the arm, released or not, never trips the bound. The path is
    scaled to about 2 s of travel at its speed, so every example is short. (A start error close
    to the tolerance is the subject of the next test.)"""
    travel = fraction * cap * 2.0
    delta = [x * travel for x in shape]
    rig = Rig(thresholds=Thresholds(joint_speed_cap_deg_s=cap))
    start = list(HOME)
    start[0] += start_error
    path = line_path(start, delta, segments)
    rig.plan(path, cap=cap, fraction=fraction, kind="goto_joint", hold=False)
    if stop_after is not None:
        rig.run(stop_after)
        rig.loop.end("p1", "released")
    rig.run_until_ended(limit=600)
    assert "guard_violation" not in rig.fault_causes, rig.host.faults
    _assert_steps_within(rig, cap)


@pytest.mark.parametrize("start_error", [0.095, 0.099, 0.1])
@pytest.mark.parametrize("cap", [1.0, 2.0])
def test_a_path_admitted_near_the_start_tolerance_runs_at_a_low_cap(
    start_error: float, cap: float
) -> None:
    """Ruling 104(a)'s purpose: a planned path may start up to the start tolerance (0.1 deg)
    from the measured position, and below about 3.2 deg/s that is more than the step bound, so
    a valid path must not end on its first tick. The first target is the path's first sample
    plus one period of profile; when the first sample is already close to the tolerance, that
    target is farther than the tolerance from the anchor. Such a path is admitted (it is within
    the tolerance) and, per ruling 91, any legitimate path that trips the bound is a defect."""
    rig = Rig(thresholds=Thresholds(joint_speed_cap_deg_s=cap))
    start = list(HOME)
    start[0] += start_error
    rig.plan(line_path(start, (2.0, 0, 0, 0, 0, 0), 4), cap=cap, fraction=1.0, kind="goto_joint")
    rig.run_until_ended(limit=2000)
    assert rig.record["fault"] != "arm_moved", "precondition: the path was admitted"
    assert "guard_violation" not in rig.fault_causes, rig.host.faults
    assert rig.record["end_reason"] == "arrived"


def _assert_steps_within(rig: Rig, cap: float) -> None:
    previous = rig.log[0].sample.q_actual_deg if rig.log and rig.log[0].sample else None
    if previous is None:
        return
    for i, target in enumerate(rig.targets):
        limit = START_TOL_DEG + bound_deg(cap) if i == 0 else bound_deg(cap)
        step = max(abs(a - b) for a, b in zip(target, previous, strict=True))
        assert step <= limit + 1e-9, (i, step, limit)
        previous = target


# -- ruling 90 ---------------------------------------------------------------------------------


def _released_into_holding(rig: Rig) -> None:
    rig.jog(0, +1)
    rig.run(20, heartbeat="m1")
    rig.loop.end("m1", "released")
    for _ in range(100):
        rig.step()
        if rig.targets[-1] == rig.targets[-2]:
            return  # the targets stopped changing: the stream holds
    raise AssertionError("the stream never reached its hold")


def test_repeated_packets_never_settle_a_stream() -> None:
    """Ruling 90: while the host gives the same packet again (same ``packet_seq``), the hold
    gets no still tick, however still it looks; the stream ends ``not_settled`` at the settle
    timeout. With new packets showing the same arm it settles within ``REST_TICKS`` ticks."""
    rig = Rig(settle_timeout_s=0.6)
    _released_into_holding(rig)
    held_from = rig.tick_no
    rig.packet_frozen = True
    rig.run_until_ended(limit=200)
    assert rig.record["fault"] == "not_settled", rig.record
    ticks = rig.tick_no - held_from
    assert ticks * PERIOD_S >= 0.6 - 2 * PERIOD_S, ticks


def test_new_packets_of_a_still_arm_settle_the_stream() -> None:
    rig = Rig(settle_timeout_s=0.6)
    _released_into_holding(rig)
    for _ in range(40):  # let the arm come to rest on its last target
        rig.step()
        if rig.host.records:
            break
    assert rig.host.records, "the stream did not settle on new packets"
    assert rig.record["fault"] is None
    assert rig.record["end_reason"] == "released"


def test_repeats_between_still_packets_add_no_still_tick() -> None:
    """Fewer than ``REST_TICKS`` new packets of an arm at rest, then the same packet over and
    over for longer than ``REST_TICKS`` ticks: the repeats add no still tick, so the stream does
    not settle while they last (it would, if each repeat counted)."""
    rig = Rig(settle_timeout_s=2.0)
    _released_into_holding(rig)
    rig.arm.tau_s = 1e-6  # from now on the arm is on its target at every tick: at rest
    rig.step()  # a packet that shows the arm moved onto the target
    for _ in range(REST_TICKS - 2):
        rig.step()
        assert not rig.host.records, "precondition: settled before REST_TICKS new packets"
    rig.packet_frozen = True
    for _ in range(3 * REST_TICKS):
        rig.step()
        assert not rig.host.records, "settled on repeated packets (ruling 90)"
    rig.packet_frozen = False
    rig.run_until_ended(limit=60)
    assert rig.record["fault"] is None  # new packets of the still arm do settle it


# -- ruling 92 (A15) ---------------------------------------------------------------------------


@pytest.mark.parametrize("future_ms", [100.0, 1000.0, 60_000.0])
def test_a_heartbeat_from_the_future_cannot_keep_a_motion_alive(future_ms: float) -> None:
    """The jog's heartbeats stop after one whose effective time is ``future_ms`` ahead of now:
    it counts as now, so the stop begins one timeout (300 ms) after it, not later."""
    rig = Rig()
    rig.jog(0, +1)
    rig.run(10, heartbeat="m1")
    sent_ns = rig.clock.now_ns
    rig.heartbeat("m1", age_ms=-future_ms)
    statuses: list[tuple[int, str | None]] = []
    for _ in range(100):
        entry = rig.step()
        statuses += [(rig.clock.now_ns, s) for _, s in entry.statuses]
        if any(s == "stopping" for _, s in statuses):
            break
    stopping_ns = next(t for t, s in statuses if s == "stopping")
    began_ms = (stopping_ns - sent_ns) / MS
    assert 300.0 <= began_ms <= 300.0 + 2 * PERIOD_S * 1000, began_ms
    assert math.isfinite(began_ms)


def test_a_start_from_the_future_is_also_taken_as_now() -> None:
    """The start counts as the first heartbeat, its time also no later than now (ruling 92):
    with no heartbeat at all, a jog started with an effective time 10 s ahead stops 300 ms
    after it started."""
    rig = Rig()
    started_ns = rig.clock.now_ns
    rig.jog(0, +1, age_ms=-10_000.0)
    stopping_ns = None
    for _ in range(100):
        entry = rig.step()
        if any(s == "stopping" for _, s in entry.statuses):
            stopping_ns = rig.clock.now_ns
            break
    assert stopping_ns is not None, "the jog never stopped"
    began_ms = (stopping_ns - started_ns) / MS
    assert 300.0 <= began_ms <= 300.0 + 3 * PERIOD_S * 1000, began_ms


# -- ruling 122(b): a plan from beyond a soft limit, after the arm moved inward ----------------

SOFT_UPPER = 168.0  # tests/looputil.py LIMITS: +-170 deg, margin 2 deg


def violation(x: float) -> float:
    """motion.md 8.1 for the rig's limits: ``max(0, soft_lower - x, x - soft_upper)``."""
    return max(0.0, -SOFT_UPPER - x, x - SOFT_UPPER)


def beyond_rig(measured_j1: float) -> Rig:
    return Rig(q0=(measured_j1, *HOME[1:]))


def inward_plan(rig: Rig, first_j1: float) -> None:
    """A planned path whose first sample has J1 at ``first_j1``, running 8 deg toward the
    middle of the range (the planner's limit rule holds between its samples)."""
    direction = -1.0 if first_j1 > 0 else 1.0
    start = (first_j1, *HOME[1:])
    rig.plan(line_path(start, (8.0 * direction, 0, 0, 0, 0, 0), 4), kind="goto_joint")


def _no_latch_nothing_sent(rig: Rig) -> None:
    assert rig.sink.sent == []
    assert rig.host.faults == [], "a fault was latched"


@pytest.mark.parametrize("side", [1.0, -1.0])
def test_a_plan_from_beyond_a_soft_limit_with_the_arm_still_there_runs_inward_and_arrives(
    side: float,
) -> None:
    """Ruling 122(b): the first sample 0.3 deg beyond the soft limit, the arm at the same place:
    admitted, every target sent is no further out than the one before (the limit rule), and the
    motion arrives with no fault."""
    rig = beyond_rig(side * 168.3)
    inward_plan(rig, side * 168.3)
    rig.run_until_ended(limit=2000)
    assert rig.record["end_reason"] == "arrived", rig.record
    assert rig.record["fault"] is None
    assert rig.host.faults == []
    levels = [violation(q[0]) for q in rig.targets]
    assert levels
    assert levels[0] <= 0.3 + 1e-6
    assert all(b <= a + 1e-6 for a, b in itertools.pairwise(levels)), levels
    assert abs(rig.targets[-1][0] - side * 160.3) < 1e-6


@pytest.mark.parametrize("side", [1.0, -1.0])
def test_a_plan_from_beyond_a_soft_limit_after_the_arm_moved_0_05_deg_inward_is_refused_arm_moved(
    side: float,
) -> None:
    """Ruling 122(b): the arm now 0.05 deg further inside than the plan's first sample (within the
    start tolerance, so the old admission let it through and the guard ended it with a
    ``guard_violation`` latch): refused ``arm_moved`` at the first tick, nothing sent, nothing
    latched, and the record says so, with both violations.

    Proven by breaking the product: without the new check in ``MotionLoop._build_path`` this test
    fails (the stream starts and ends with ``guard_violation``, latched)."""
    rig = beyond_rig(side * 168.25)
    inward_plan(rig, side * 168.3)
    rig.run(5)
    _no_latch_nothing_sent(rig)
    record = rig.record
    assert (record["end_reason"], record["fault"]) == ("fault", "arm_moved"), record
    detail = record["fault_detail"]
    assert detail["joint"] == 1
    assert detail["violation_deg"] == pytest.approx(0.3, abs=1e-9)
    assert detail["measured_violation_deg"] == pytest.approx(0.25, abs=1e-9)
    assert detail["offset_deg"] == pytest.approx(0.05, abs=1e-9)
    assert detail["offset_deg"] <= START_TOL_DEG


@pytest.mark.parametrize("side", [1.0, -1.0])
def test_a_plan_from_beyond_a_soft_limit_with_the_arm_further_outside_is_admitted(
    side: float,
) -> None:
    """The arm 0.05 deg further OUT than the first sample: the first sample's violation (0.3) is
    below the arm's (0.35), so the limit rule allows it: admitted, and it arrives."""
    rig = beyond_rig(side * 168.35)
    inward_plan(rig, side * 168.3)
    rig.run_until_ended(limit=2000)
    assert rig.record["end_reason"] == "arrived", rig.record
    assert rig.host.faults == []


@pytest.mark.parametrize(
    ("measured_j1", "first_j1"),
    [(167.9, 167.95), (168.05, 167.98), (100.0, 100.08), (-167.9, -167.99)],
    ids=["both-inside", "arm-beyond-path-inside", "mid-range", "lower-inside"],
)
def test_a_plan_that_starts_inside_the_range_is_unaffected(
    measured_j1: float, first_j1: float
) -> None:
    rig = beyond_rig(measured_j1)
    inward_plan(rig, first_j1)
    rig.run_until_ended(limit=2000)
    assert rig.record["end_reason"] == "arrived", rig.record
    assert rig.host.faults == []


def test_a_jog_from_beyond_a_soft_limit_runs_inward_and_is_refused_outward_as_before() -> None:
    """Ruling 122(b) touches planned paths only: from 0.3 deg beyond the upper soft limit a jog
    inward runs (the arm moves toward the range), one outward has no room and ends ``arrived``
    (``at_limit``) with nothing sent (motion.md 6, 8.1)."""
    rig = beyond_rig(168.3)
    rig.jog(0, -1)
    rig.run(20, heartbeat="m1")
    assert rig.sink.sent, "the inward jog sent nothing"
    assert rig.arm.q[0] < 168.3
    rig.loop.end("m1", "released")
    rig.run_until_ended(limit=400)
    assert rig.record["fault"] is None
    rig = beyond_rig(168.3)
    rig.jog(0, +1)
    rig.run(3)
    _no_latch_nothing_sent(rig)
    assert rig.record["end_reason"] == "arrived"
    assert rig.record["fault_detail"] == {"at_limit": True}


@settings(max_examples=200)
@given(
    side=st.sampled_from([1.0, -1.0]),
    arm_from_limit=st.floats(-0.5, 0.5),
    offset=st.floats(-0.099, 0.099),
    step=st.floats(-3.0, 3.0).filter(lambda x: abs(x) >= 0.01),
)
def test_a_plan_the_first_tick_admits_is_never_turned_away_by_the_guards_limit_rule(
    side: float, arm_from_limit: float, offset: float, step: float
) -> None:
    """Around a soft limit: the arm anywhere within 0.5 deg of it, the plan's first sample within
    the start tolerance of the arm, its second sample allowed after the first by the limit rule
    (as the planner makes them). Refused ``arm_moved`` exactly when the first sample violates
    the limit by more than the arm does (ruling 122(b), the formula of motion.md 8.1 written
    here); otherwise the first tick sends a target that the limit rule allows after the measured
    position, and no ``guard_violation`` is raised."""
    measured = side * (SOFT_UPPER + arm_from_limit)
    first_j1 = measured + offset
    second = first_j1 + step
    v_first = violation(first_j1)
    assume(violation(second) == 0.0 or violation(second) <= v_first)
    rig = beyond_rig(measured)
    start = (first_j1, *HOME[1:])
    end = (second, *HOME[1:])
    rig.plan(JointPath(samples=(start, end)), kind="goto_joint")  # type: ignore[arg-type]
    rig.run(3)
    refused = not (v_first == 0.0 or v_first <= violation(measured))
    if refused:
        _no_latch_nothing_sent(rig)
        assert rig.record["fault"] == "arm_moved", rig.record
        return
    assert "guard_violation" not in rig.fault_causes, rig.host.faults
    assert rig.sink.sent, "an admitted plan sent nothing on its first tick"
    target = rig.targets[0][0]
    assert violation(target) == 0.0 or violation(target) <= violation(measured) + 1e-6


# -- ruling 125(b): the one plan-start rule of the core's admission and the loop's first tick -----


def spec_violation(joint: int, x: float) -> float:
    """motion.md 8.1 for the rig's limits (+-170 deg, margin 2: soft limits +-168 on every joint),
    written here; infinite for a value that is not a number (it is never within any limit)."""
    del joint
    if not math.isfinite(x):
        return math.inf
    return max(0.0, -SOFT_UPPER - x, x - SOFT_UPPER)


def spec_refused(first: tuple[float, ...], measured: tuple[float, ...]) -> str | None:
    """motion.md 6 and 8.3 with ruling 122(b): the start tolerance first (a first sample more than
    ``START_TOL_DEG`` from the measured angle, or not a number, in any joint), then the limit rule
    against the measured position (the first sample is allowed after the measured angle when its
    violation is 0 or no larger than the measured angle's). The reason, or None."""
    for j in range(6):
        off = abs(first[j] - measured[j])
        if not off <= START_TOL_DEG:
            return "tolerance"
    for j in range(6):
        v_first = spec_violation(j, first[j])
        if not (v_first == 0.0 or v_first <= spec_violation(j, measured[j])):
            return "limit"
    return None


def at(j: int, value: float) -> tuple[float, ...]:
    return tuple(value if k == j else HOME[k] for k in range(6))


@settings(max_examples=600)
@given(
    joint=st.integers(0, 5),
    side=st.sampled_from([1.0, -1.0]),
    measured_from_limit=st.floats(-0.5, 0.5),
    offset=st.floats(-0.15, 0.15),
)
def test_plan_start_refusal_is_the_start_tolerance_then_the_limit_rule(
    joint: int, side: float, measured_from_limit: float, offset: float
) -> None:
    """Ruling 125(b): ``plan_start_refusal`` is the one function of the core's admission and of
    the loop's first tick. Around a soft limit (the measured angle within 0.5 deg of it, on either
    side, at either end, on any joint; the first sample up to 0.15 deg from it): refused exactly
    when the formula of the specification, written here, refuses; for the start tolerance the
    detail names the joint and the offset, for the limit rule also both violations."""
    measured = at(joint, side * (SOFT_UPPER + measured_from_limit))
    first = at(joint, measured[joint] + offset)
    refusal = plan_start_refusal(LIMITS, first, measured)  # type: ignore[arg-type]
    expected = spec_refused(first, measured)
    assert (refusal is not None) is (expected is not None), (expected, refusal)
    if refusal is None:
        return
    assert refusal["joint"] == joint + 1
    assert refusal["offset_deg"] == pytest.approx(abs(first[joint] - measured[joint]), abs=1e-12)
    assert ("violation_deg" in refusal) is (expected == "limit"), refusal
    if expected == "limit":
        assert refusal["violation_deg"] == pytest.approx(spec_violation(joint, first[joint]))
        assert refusal["measured_violation_deg"] == pytest.approx(
            spec_violation(joint, measured[joint])
        )


@pytest.mark.parametrize("joint", range(6))
def test_plan_start_refusal_at_the_edges_of_both_rules(joint: int) -> None:
    """Exactly at and just beyond each edge. Tolerance: a first sample exactly ``START_TOL_DEG``
    (the double 0.1 = 0.1 - 0.0) from the measured angle is within; one unit in the last place
    more is not. Limit rule: the first sample exactly as far beyond the soft limit as the arm is
    allowed; one unit in the last place further out refused; further in, allowed; a first sample
    inside the range always allowed after an arm beyond it."""
    assert START_TOL_DEG == 0.1
    zero = at(joint, 0.0)
    assert plan_start_refusal(LIMITS, at(joint, 0.1), zero) is None  # type: ignore[arg-type]
    beyond_tol = at(joint, math.nextafter(0.1, 1.0))
    assert plan_start_refusal(LIMITS, beyond_tol, zero) is not None  # type: ignore[arg-type]
    for side in (1.0, -1.0):
        cases = [
            (168.25, 168.25, True),  # as far out as the arm
            (168.25, math.nextafter(168.25, math.inf), False),  # one unit further out
            (168.25, 168.2, True),  # further in
            (168.04, 167.99, True),  # inside the range, the arm beyond it
            (167.95, 168.0, True),  # on the soft limit: no violation
            (167.95, math.nextafter(168.0, math.inf), False),  # just beyond, the arm inside
        ]
        for measured_j, first_j, allowed in cases:
            measured = at(joint, side * measured_j)
            first = at(joint, side * first_j)
            refusal = plan_start_refusal(LIMITS, first, measured)  # type: ignore[arg-type]
            assert (refusal is None) is (spec_refused(first, measured) is None)
            assert (refusal is None) is allowed, (side, measured_j, first_j, refusal)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("where", ["first", "measured"])
def test_plan_start_refusal_never_starts_from_a_value_that_is_not_a_number(
    bad: float, where: str
) -> None:
    first = at(3, bad) if where == "first" else HOME
    measured = at(3, bad) if where == "measured" else HOME
    refusal = plan_start_refusal(LIMITS, first, measured)  # type: ignore[arg-type]
    assert refusal is not None
    assert refusal["joint"] == 4


def test_plan_start_refusal_judges_every_joint_and_names_the_first_refused() -> None:
    """The limit rule on joint 5 refuses although joints 1 to 4 are fine; with two joints out of
    tolerance the one named is the worst (as built: the largest offset)."""
    measured = (*HOME[:4], 168.25, HOME[5])
    first = (*HOME[:4], 168.3, HOME[5])
    refusal = plan_start_refusal(LIMITS, first, measured)  # type: ignore[arg-type]
    assert refusal is not None
    assert refusal["joint"] == 5
    first = (HOME[0] + 0.2, HOME[1], HOME[2] - 0.5, *HOME[3:])
    refusal = plan_start_refusal(LIMITS, first, HOME)  # type: ignore[arg-type]
    assert refusal is not None
    assert refusal["joint"] == 3
