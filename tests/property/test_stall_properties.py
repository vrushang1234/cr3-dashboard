"""The stall monitor over motions (motion.md 10; BOARD.md rulings 122(a) and 125(a), (d)).

Every expected result comes from a reference written here from the text of `motion.md` 10, not
from the product's arithmetic. With `L` the robot's tracking lag in ticks and
`W = STALL_WINDOW_TICKS + L`: over the last `W` changes, `cmd` is the plain sum of
`|g[k] - g[k-1]|` over the OLDEST 20 of them and `moved` the same sum for the measured angle over
ALL `W`, both summed exactly (each float term as the whole number of units of `2**-1074` it is);
a joint is stalled when `cmd >= 0.3` and `moved < 0.2 * cmd` (the parameters as the doubles 0.3
and 0.2); nothing is decided before `W + 1` updates. Update `n` (from 0) brings change `n`, so at
update `n >= W` the window holds the changes `n - W + 1 .. n` and `cmd` the changes
`n - W + 1 .. n - L`. Two older rules are kept here for one comparison each: the rule of ruling
122 (`L = 0`, the window of 20), and the net-change rule of Phase 3, to show where they agree.

Commanded motions are made the way the loop makes them: a joint path through `path_limits` and the
run profile (`motion.md` 5.3, 5.4; `PLAN_SPEED_FACTOR`, the curvature term included), sampled once
per tick. The arm models are this tester's: an arm that repeats its target a whole number of ticks
late, a first-order follower of the target sent on the previous tick (time constant `tau`), an arm
that stops dead, one that makes a share of every commanded change, and reading noise. All of it is
pure and deterministic; nothing here reads a clock or opens a socket.

Quantities derived for these tests (from the rule, not from the product):

- **The guarantee** (motion.md 10, ruling 125(a)). An arm that repeats its target `d <= L` ticks
  late has, over the `W` changes of a window, the target's changes over a span that contains the
  oldest 20 of them, term for term the same floats: `moved >= cmd`, never `stalled`. This holds
  exactly, for any path.
- **A stopped arm.** An arm whose last change is change `k0 - 1` has `moved == 0` in every window
  whose oldest change is `k0` or later, that is from update `k0 + W - 1` on. It is caught no later
  than the first update `n >= max(W, k0 + W - 1)` at which some joint's `cmd` (the oldest 20
  changes) is at least 0.3 deg. That is the bound of ruling 122 (`k0 + 19`, the first such `n`)
  plus `L`. Reading noise whose tick-to-tick change is at most `e` adds at most `W e` to `moved`.
- **A steady share** (ruling 125(d)). An arm that makes a share `f` of every commanded change at a
  steady speed has `moved = W f c` against `cmd = 20 c`: stalled exactly when
  `f < 0.2 * 20 / W` (0.148 at `L = 7`, 0.118 at `L = 14`).
- **Noise on a stalled arm.** A still arm whose reading alternates by `d` every tick has
  `moved = W d`: it is caught while `d < 0.2 * cmd / W`. At the minimum armed travel (0.3 deg in
  the oldest 20 changes) that is 0.00222 deg per tick at `L = 7` and 0.00176 at `L = 14` (0.003
  under ruling 122); at a steady `v` deg/s it is `0.12 v / W` (0.00444 v and 0.00353 v).
"""

from __future__ import annotations

import itertools
import math
import random
from collections.abc import Callable, Sequence
from fractions import Fraction

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from backend.control.loop import PLAN_SPEED_FACTOR
from backend.control.path import JointPath, PathLimits, path_limits, path_metrics
from backend.control.profile import PathProfile, profile_duration_s
from backend.safety.monitors import (
    STALL_MIN_TRAVEL_DEG,
    STALL_RATIO,
    STALL_WINDOW_TICKS,
    TRACK_TICKS,
    StallMonitor,
    TrackingMonitor,
)

Joints = tuple[float, float, float, float, float, float]

DT_S = 0.030
WINDOW = 20
JOINT_CAP_DEG_S = 36.0
J3 = 2  # the joint that turns back in ruling 122's case (Python index)
TRACK_MARGIN_DEG = 1.0  # motion.md 2
LAGS = tuple(range(2, 15))  # L over the allowed tracking lags, 0.05 to 0.40 s (motion.md 10)
PROVISIONAL_L = 7  # ceil(0.20 / 0.030)

# Exact values: every finite double is a whole number of units of 2**-1074.
SCALE = 1 << 1074
MIN_TRAVEL = Fraction(0.3)
RATIO = Fraction(0.2)


def test_the_constants_of_motion_md_2() -> None:
    assert (STALL_WINDOW_TICKS, STALL_MIN_TRAVEL_DEG, STALL_RATIO) == (WINDOW, 0.3, 0.2)
    assert PLAN_SPEED_FACTOR == 0.95
    assert TRACK_TICKS == 3


def track_lag_s(lag: int) -> float:
    """The largest allowed tracking lag that gives ``L = lag`` (its tracking window is the widest,
    so the tracking monitor is at its slowest)."""
    return min(lag * DT_S, 0.40)


# -- the references ------------------------------------------------------------------------------


def exact_units(x: float) -> int:
    """``x`` (finite, >= 0) as the whole number of units of 2**-1074 it is."""
    numerator, denominator = x.as_integer_ratio()
    return numerator * (SCALE // denominator)


MIN_TRAVEL_UNITS = exact_units(0.3)
RATIO_NUM, RATIO_DEN = (0.2).as_integer_ratio()


def change_units(series: Sequence[Joints]) -> list[list[int]]:
    """Change ``k`` (from update ``k - 1`` to ``k``) per joint, exactly; change 0 is nothing."""
    return [[0] * 6] + [
        [exact_units(abs(series[k][j] - series[k - 1][j])) for j in range(6)]
        for k in range(1, len(series))
    ]


def cmd_units(g: Sequence[Joints], lag: int) -> list[list[int]]:
    """Per update, per joint, ``cmd`` of motion.md 10 (0 before the window is full)."""
    span = WINDOW + lag
    terms = change_units(g)
    return [
        [sum(terms[k][j] for k in range(n - span + 1, n - lag + 1)) for j in range(6)]
        if n >= span
        else [0] * 6
        for n in range(len(g))
    ]


def reference(g: Sequence[Joints], m: Sequence[Joints], lag: int) -> list[int | None]:
    """motion.md 10 as it now stands, recomputed from scratch for every update of the series."""
    span = WINDOW + lag
    g_terms = change_units(g)
    m_terms = change_units(m)
    out: list[int | None] = []
    for n in range(len(g)):
        found = None
        if n >= span:
            for j in range(6):
                cmd = sum(g_terms[k][j] for k in range(n - span + 1, n - lag + 1))
                moved = sum(m_terms[k][j] for k in range(n - span + 1, n + 1))
                if cmd >= MIN_TRAVEL_UNITS and moved * RATIO_DEN < RATIO_NUM * cmd:
                    found = j
                    break
        out.append(found)
    return out


def reference_122(g: Sequence[Joints], m: Sequence[Joints]) -> list[int | None]:
    """The rule of ruling 122, as this file's reference had it before ruling 125: path lengths over
    the last 20 changes, both of them."""
    out: list[int | None] = []
    for n in range(len(g)):
        if n < WINDOW:
            out.append(None)
            continue
        found = None
        for j in range(6):
            cmd = sum(
                (Fraction(abs(g[k][j] - g[k - 1][j])) for k in range(n - 19, n + 1)), Fraction(0)
            )
            moved = sum(
                (Fraction(abs(m[k][j] - m[k - 1][j])) for k in range(n - 19, n + 1)), Fraction(0)
            )
            if cmd >= MIN_TRAVEL and moved < RATIO * cmd:
                found = j
                break
        out.append(found)
    return out


def reference_phase3(g: Sequence[Joints], m: Sequence[Joints]) -> list[int | None]:
    """The Phase 3 rule: net change over the window of 20, the arm's taken in the commanded
    direction (the ratio compared exactly)."""
    out: list[int | None] = []
    for n in range(len(g)):
        found = None
        if n >= WINDOW:
            for j in range(6):
                cmd = g[n][j] - g[n - WINDOW][j]
                if abs(cmd) < 0.3:
                    continue
                moved = (m[n][j] - m[n - WINDOW][j]) * math.copysign(1.0, cmd)
                if Fraction(moved) < RATIO * Fraction(abs(cmd)):
                    found = j
                    break
        out.append(found)
    return out


def tracking_reference(
    g: Sequence[Joints], m: Sequence[Joints], track: Sequence[float]
) -> int | None:
    """motion.md 10, tracking: the first update ending ``TRACK_TICKS`` consecutive updates on each
    of which some joint has ``|g - m| > track``."""
    run = 0
    for n in range(len(g)):
        if any(abs(g[n][j] - m[n][j]) > track[j] for j in range(6)):
            run += 1
            if run >= 3:
                return n
        else:
            run = 0
    return None


def product(g: Sequence[Joints], m: Sequence[Joints], lag: int) -> list[int | None]:
    mon = StallMonitor(lag_ticks=lag)
    return [mon.update(a, b) for a, b in zip(g, m, strict=True)]


def product_tracking(g: Sequence[Joints], m: Sequence[Joints], track: Joints) -> int | None:
    mon = TrackingMonitor(track)
    for n, (a, b) in enumerate(zip(g, m, strict=True)):
        if mon.update(a, b) is not None:
            return n
    return None


def first(results: Sequence[int | None]) -> tuple[int, int] | None:
    """(update, joint) of the first fault, or None."""
    for n, j in enumerate(results):
        if j is not None:
            return n, j
    return None


def stopped_bound(g: Sequence[Joints], k0: int, lag: int) -> int | None:
    """The first update ``n >= max(W, k0 + W - 1)`` at which some joint's ``cmd`` is at least
    0.3 deg: an arm whose last change is change ``k0 - 1`` must be caught by then."""
    span = WINDOW + lag
    for n, row in enumerate(cmd_units(g, lag)):
        if n >= max(span, k0 + span - 1) and max(row) >= MIN_TRAVEL_UNITS:
            return n
    return None


# -- commanded motions and arms ------------------------------------------------------------------


def run_limits(path: JointPath, fraction: float) -> PathLimits:
    metrics = path_metrics(path, tool_travel_mm=(0.0,) * (len(path.samples) - 1))
    return path_limits(
        metrics,
        speed_fraction=fraction,
        joint_caps_deg_s=(JOINT_CAP_DEG_S,) * 6,
        tool_cap_mm_s=None,
        factor=PLAN_SPEED_FACTOR,
    )


def commanded(path: JointPath, fraction: float, *, hold_ticks: int = 40) -> list[Joints]:
    """The generator's target at every tick of the run (from the start sample), as the loop makes
    it (motion.md 5.3 and 5.4), then held for ``hold_ticks``."""
    profile = PathProfile(path.length, run_limits(path, fraction))
    out = [path.at(0.0)]
    for _ in range(100_000):
        state = profile.step()
        out.append(path.at(state.s))
        if state.finished:
            break
    assert profile.error is None
    return out + [out[-1]] * hold_ticks


def fraction_for(path: JointPath, duration_s: float) -> float:
    """The speed fraction that makes the run last ``duration_s`` (bisection; the duration falls
    as the fraction rises)."""

    def duration(f: float) -> float:
        return profile_duration_s(path.length, run_limits(path, f))

    lo, hi = 1e-4, 1.0
    assert duration(hi) <= duration_s * 1.01, f"{duration_s} s is too short for this path"
    for _ in range(60):
        mid = math.sqrt(lo * hi)
        lo, hi = (mid, hi) if duration(mid) > duration_s else (lo, mid)
    return hi


def shaped_path(shape: Callable[[float], float], lead_deg: float, segments: int = 120) -> JointPath:
    """J3 follows ``shape(u)`` and J1 ``lead_deg * u`` for ``u`` from 0 to 1; the others rest."""
    samples = tuple(
        (lead_deg * i / segments, 0.0, shape(i / segments), 0.0, 0.0, 0.0)
        for i in range(segments + 1)
    )
    return JointPath(samples=samples)


def turn(rise_deg: float, fall_deg: float) -> Callable[[float], float]:
    """A smooth joint motion that rises ``rise_deg``, turns, and falls ``fall_deg`` (a parabola in
    the path fraction, as a joint along a straight line of the tool turns back)."""
    end = rise_deg - fall_deg
    # q(u) = a u - b u^2 with a^2 / (4 b) = rise and a - b = end
    a = 2 * rise_deg + 2 * math.sqrt(rise_deg * (rise_deg - end))
    b = a - end
    return lambda u: a * u - b * u * u


RULING_TURN = turn(0.31, 2.4)  # ruling 122(a): J3 rises 0.31 deg, then falls 2.4 deg


def several_turns(u: float) -> float:
    return 0.8 * math.sin(2.0 * math.pi * 1.5 * u)  # three turns


def cosine_through(points: Sequence[float], u: float) -> float:
    """A smooth curve through ``points`` at even spacing of ``u`` (zero slope at each point), so
    a joint turns back wherever the points do."""
    k = len(points) - 1
    x = u * k
    i = min(int(x), k - 1)
    w = (1.0 - math.cos(math.pi * (x - i))) / 2.0
    return points[i] + (points[i + 1] - points[i]) * w


def late_by(g: Sequence[Joints], d: int) -> list[Joints]:
    """The arm repeats its target ``d`` ticks late (at rest at the start before that)."""
    return [g[max(k - d, 0)] for k in range(len(g))]


def lagged(
    g: Sequence[Joints],
    tau_s: float,
    *,
    frozen_from: int | None = None,
    noise_deg: float = 0.0,
    seed: int = 0,
) -> list[Joints]:
    """A first-order follower of the previous tick's target (time constant ``tau_s``), frozen from
    update ``frozen_from`` on if given (its last change is then change ``frozen_from - 1``), its
    reading carrying uniform noise of +-``noise_deg``."""
    rng = random.Random(seed)
    alpha = 1.0 - math.exp(-DT_S / tau_s)
    arm = list(g[0])
    out = []
    for k in range(len(g)):
        if k > 0 and (frozen_from is None or k < frozen_from):
            for j in range(6):
                arm[j] += (g[k - 1][j] - arm[j]) * alpha
        out.append(tuple(a + rng.uniform(-noise_deg, noise_deg) for a in arm))  # type: ignore[misc]
    return out


def share_of(g: Sequence[Joints], share: float) -> list[Joints]:
    """The arm makes ``share`` of every commanded change (of its displacement from the start)."""
    return [tuple(g[0][j] + share * (q[j] - g[0][j]) for j in range(6)) for q in g]  # type: ignore[misc]


def healthy_arms(lag: int) -> dict[str, Callable[[Sequence[Joints]], list[Joints]]]:
    """Arms that trail by no more than the tracking lag ``lag`` ticks: repeating the target
    ``lag // 2`` or ``lag`` ticks late; first-order followers with ``tau`` half and all of
    ``lag`` ticks; the last also with reading noise of +-0.0005 deg."""
    tau = lag * DT_S
    return {
        f"late {lag // 2} ticks": lambda g: late_by(g, lag // 2),
        f"late {lag} ticks": lambda g: late_by(g, lag),
        f"lag {tau / 2:.3f} s": lambda g: lagged(g, tau / 2),
        f"lag {tau:.3f} s": lambda g: lagged(g, tau),
        f"lag {tau:.3f} s, noise": lambda g: lagged(g, tau, noise_deg=0.0005, seed=125),
    }


DURATIONS_S = (1.0, 1.5, 2.0, 3.0, 4.0)


def ruling_run(duration_s: float, lead_deg: float) -> list[Joints]:
    path = shaped_path(RULING_TURN, lead_deg)
    g = commanded(path, fraction_for(path, duration_s))
    assert abs((len(g) - 41) * DT_S - duration_s) <= 0.05, "precondition: the run's duration"
    return g


def finding_run() -> list[Joints]:
    """The finding of ruling 125(a): J6 rests for the first half of the path and then moves
    3 deg; at speed fraction 1 its target starts at up to the curvature term's bound."""
    samples = tuple(
        tuple(cosine_through((0.0, 0.0, 3.0), i / 60) if j == 5 else 0.0 for j in range(6))
        for i in range(61)
    )
    return commanded(JointPath(samples=samples), 1.0)  # type: ignore[arg-type]


# -- the older rules, each for its one comparison ------------------------------------------------

GRID = 2.0**-12  # positions on a dyadic grid: every difference and sum below is exact


@st.composite
def one_way_motions(draw: st.DrawFn) -> tuple[list[Joints], list[Joints]]:
    ticks = draw(st.integers(21, 70))
    direction = [draw(st.sampled_from([1, -1])) for _ in range(6)]
    steps_g = draw(
        st.lists(
            st.lists(st.integers(0, 400), min_size=6, max_size=6), min_size=ticks, max_size=ticks
        )
    )
    # The arm moves the same way as the command, by a share of each step near the ratio, or not.
    shares = draw(
        st.lists(
            st.lists(st.sampled_from([0, 0, 1, 2, 3, 4, 5, 8, 16]), min_size=6, max_size=6),
            min_size=ticks,
            max_size=ticks,
        )
    )
    g = [(0.0,) * 6]
    m = [(0.0,) * 6]
    for k in range(ticks):
        g.append(tuple(g[-1][j] + direction[j] * steps_g[k][j] * GRID for j in range(6)))  # type: ignore[arg-type]
        m.append(
            tuple(
                m[-1][j] + direction[j] * (steps_g[k][j] * shares[k][j] // 20) * GRID
                for j in range(6)
            )  # type: ignore[arg-type]
        )
    return g, m


@st.composite
def walks(draw: st.DrawFn, min_ticks: int = 21, max_ticks: int = 90) -> tuple[list, list]:
    """A target and an arm wandering on the dyadic grid, either way, with long rests and steps
    of every size from nothing up (so windows armed and not, at and near the ratio)."""
    ticks = draw(st.integers(min_ticks, max_ticks))
    step = st.sampled_from([0, 0, 0, 1, -1, 3, -3, 40, -40, 400, -400, 2000])
    rows = st.lists(step, min_size=6, max_size=6)
    steps_g = draw(st.lists(rows, min_size=ticks, max_size=ticks))
    steps_m = draw(st.lists(rows, min_size=ticks, max_size=ticks))
    g = [(0.0,) * 6]
    m = [(0.0,) * 6]
    for k in range(ticks):
        g.append(tuple(g[-1][j] + steps_g[k][j] * GRID for j in range(6)))  # type: ignore[arg-type]
        m.append(tuple(m[-1][j] + steps_m[k][j] * GRID for j in range(6)))  # type: ignore[arg-type]
    return g, m


@settings(max_examples=300, suppress_health_check=[HealthCheck.too_slow])
@given(one_way_motions())
def test_with_no_lag_allowance_one_way_motion_gives_the_phase_3_result(
    motion: tuple[list[Joints], list[Joints]],
) -> None:
    """Ruling 122(a): "for a joint that moves one way it is the same rule". With ``L = 0`` (the
    window of ruling 122), command and arm moving each joint one way on a dyadic grid: at every
    update the monitor returns what the Phase 3 rule (net change) returns."""
    g, m = motion
    assert product(g, m, 0) == reference_phase3(g, m)


@settings(max_examples=300, suppress_health_check=[HealthCheck.too_slow])
@given(walks())
def test_with_no_lag_allowance_the_monitor_is_the_rule_of_ruling_122(
    motion: tuple[list[Joints], list[Joints]],
) -> None:
    """Ruling 125(a) with ``L = 0``: ``W = 20`` and ``cmd`` over all of it, which is the rule of
    ruling 122 exactly, compared at every update with this file's reference of that rule as it
    was written before ruling 125."""
    g, m = motion
    assert product(g, m, 0) == reference_122(g, m)


@settings(max_examples=300, suppress_health_check=[HealthCheck.too_slow])
@given(walks(max_ticks=110), st.integers(0, 30))
def test_the_monitor_equals_the_reference_at_every_update_for_any_lag(
    motion: tuple[list[Joints], list[Joints]], lag: int
) -> None:
    """Any ``L`` from 0 to 30, wandering series (turns, rests, steps of every size): the monitor's
    answer equals the reference of motion.md 10 at every update."""
    g, m = motion
    assert product(g, m, lag) == reference(g, m, lag)


# -- the guarantee the rule is built on ----------------------------------------------------------


@st.composite
def random_motions(draw: st.DrawFn, hold_ticks: int = 30) -> tuple[list[Joints], dict]:
    """A joint path through up to five points per joint (so with up to three turns each), run at
    a random speed fraction of a 36 deg/s cap by the loop's generator."""
    points = [
        [0.0, *draw(st.lists(st.floats(-6.0, 6.0), min_size=1, max_size=4))] for _ in range(6)
    ]
    segments = 60

    def build() -> JointPath:
        samples = tuple(
            tuple(cosine_through(points[j], i / segments) for j in range(6))
            for i in range(segments + 1)
        )
        return JointPath(samples=samples)  # type: ignore[arg-type]

    path = build()
    if path_metrics(path, tool_travel_mm=(0.0,) * segments).d_deg < 1e-3:
        points[0][-1] = 3.0
        path = build()
    fraction = draw(st.floats(0.05, 1.0))
    g = commanded(path, fraction, hold_ticks=hold_ticks)
    return g, {"fraction": fraction, "points": points}


@settings(max_examples=200, suppress_health_check=[HealthCheck.too_slow])
@given(random_motions(), st.sampled_from(LAGS), st.data())
def test_an_arm_that_repeats_its_target_up_to_l_ticks_late_is_never_stalled(
    motion: tuple[list[Joints], dict], lag: int, data: st.DataObject
) -> None:
    """Ruling 125(a), the guarantee: any path the loop's profile makes, any ``L`` from 2 to 14 and
    an arm that repeats its target ``d`` ticks late for any ``d`` from 0 to ``L``: never
    ``stalled``, at any update; the reference agrees."""
    g, _ = motion
    d = data.draw(st.integers(0, lag), label="d")
    m = late_by(g, d)
    assert product(g, m, lag) == [None] * len(g)
    assert reference(g, m, lag) == [None] * len(g)


@pytest.mark.parametrize("lag", LAGS)
def test_every_delay_up_to_l_on_the_paths_of_ruling_122_is_never_stalled(lag: int) -> None:
    """The guarantee, exhaustively over ``d`` from 0 to ``L`` on ruling 122's turn (1 to 4 s, J3
    alone and led by J1 with 15 deg), the three turns and the finding's path. (That one tick more
    than ``L`` is not covered is shown in ``tests/unit/safety/test_monitors.py`` on a single step
    of the target.)"""
    runs = [ruling_run(d_s, lead) for d_s in DURATIONS_S for lead in (0.0, 15.0)]
    path = shaped_path(several_turns, 0.0)
    runs.append(commanded(path, fraction_for(path, 3.0)))
    runs.append(finding_run())
    for g in runs:
        for d in range(lag + 1):
            assert first(product(g, late_by(g, d), lag)) is None, (lag, d)


# -- a healthy arm: no lag beyond the tracking lag -----------------------------------------------


@pytest.mark.parametrize("lag", [2, PROVISIONAL_L, 14])
@pytest.mark.parametrize("lead_deg", [0.0, 10.0, 15.0])
@pytest.mark.parametrize("duration_s", DURATIONS_S)
def test_a_healthy_arm_is_never_stalled_where_a_joint_turns_back(
    duration_s: float, lead_deg: float, lag: int
) -> None:
    """Ruling 122(a)'s case: J3 rises 0.31 deg, turns and falls 2.4 deg, over 1 to 4 s (alone, or
    while J1 leads with 10 or 15 deg). Every healthy arm of ``healthy_arms(L)`` (none trailing by
    more than the tracking lag): no fault at any update, and the reference agrees. (Under ruling
    122 the 0.4 s follower of the 1 s run led by 15 deg was stalled at the first decision; it is a
    healthy arm for ``L = 14`` and is not stalled now.)"""
    g = ruling_run(duration_s, lead_deg)
    for name, arm in healthy_arms(lag).items():
        m = arm(g)
        assert first(product(g, m, lag)) is None, name
        assert first(reference(g, m, lag)) is None, name


@pytest.mark.parametrize("lag", [2, PROVISIONAL_L, 14])
def test_a_sharp_turn_at_the_fastest_speed_its_curvature_allows(lag: int) -> None:
    """The sharpest turn a path can hold: J3 rises 0.31 deg and falls 2.4 deg with a corner
    between two samples, at speed fraction 1, where the curvature term sets the speed."""

    def kink(u: float) -> float:
        r = 0.31 / 2.71
        return 0.31 * u / r if u <= r else 0.31 - 2.4 * (u - r) / (1 - r)

    g = commanded(shaped_path(kink, 0.0), 1.0)
    for name, arm in healthy_arms(lag).items():
        assert first(product(g, arm(g), lag)) is None, name


@pytest.mark.parametrize("lag", [2, PROVISIONAL_L, 14])
@pytest.mark.parametrize(
    ("shape", "lead_deg", "duration_s"),
    [
        (several_turns, 0.0, 3.0),
        (several_turns, 15.0, 4.0),
        (turn(0.01, 24.0), 10.0, 2.0),  # turns at u = 0.0004: the very start
        (turn(0.2, 3.0), 10.0, 1.5),  # turns at u = 0.11
        (turn(2.4, 0.001), 10.0, 2.0),  # turns 0.001 deg before the end: the very end
        (turn(0.31, 0.05), 10.0, 1.5),  # rises 0.31, turns late, falls 0.05 deg at the end
    ],
    ids=[
        "three-turns-alone",
        "three-turns-led",
        "turn-at-start",
        "early-turn",
        "turn-at-end",
        "small-turn-at-end",
    ],
)
def test_several_turns_and_turns_at_the_ends_never_stall_a_healthy_arm(
    shape: Callable[[float], float], lead_deg: float, duration_s: float, lag: int
) -> None:
    """No healthy arm is stalled. (Under ruling 122 the turn at the very start stalled an arm
    0.2 s late at the first decision: the target had moved 1.22 deg, the arm 0.21 deg. With the
    lag allowance it is not.)"""
    path = shaped_path(shape, lead_deg)
    g = commanded(path, fraction_for(path, duration_s))
    for name, arm in healthy_arms(lag).items():
        m = arm(g)
        assert first(product(g, m, lag)) is None, name
        assert first(reference(g, m, lag)) is None, name


@pytest.mark.parametrize("lag", LAGS)
def test_a_joint_that_rests_and_then_starts_briskly_does_not_stall_a_healthy_arm(
    lag: int,
) -> None:
    """The finding of ruling 125(a), now an ordinary test. J6 rests for half the path and then
    moves 3 deg, starting at the curvature term's bound; the arm follows with a first-order lag of
    ``tau`` up to ``L`` ticks (with and without reading noise): never stalled. Under ruling 122
    (``L = 0``) the same arm with ``tau`` from 0.07 s was stalled at update 21, on J6."""
    g = finding_run()
    taus = sorted({0.05, 0.07, 0.1, 0.15, 0.21, 0.3, 0.42, lag * DT_S})
    for tau_s in (t for t in taus if t <= lag * DT_S + 1e-12):
        for noise in (0.0, 0.0005):
            m = lagged(g, tau_s, noise_deg=noise, seed=lag)
            assert first(product(g, m, lag)) is None, (tau_s, noise)
            assert first(reference(g, m, lag)) is None, (tau_s, noise)
    for tau_s in (0.07, 0.1, 0.15):
        m = lagged(g, tau_s)
        assert first(reference_122(g, m)) == (21, 5)
        assert first(product(g, m, 0)) == (21, 5)


def healthy_case(g: list[Joints], lag: int, tau_s: float, noise_deg: float, seed: int, info: dict):
    m = lagged(g, tau_s, noise_deg=noise_deg, seed=seed)
    found = first(product(g, m, lag))
    if found is not None:
        n, j = found
        span = WINDOW + lag
        cmd = float(
            sum(Fraction(abs(g[k][j] - g[k - 1][j])) for k in range(n - span + 1, n - lag + 1))
        )
        moved = float(sum(Fraction(abs(m[k][j] - m[k - 1][j])) for k in range(n - span + 1, n + 1)))
        raise AssertionError(
            f"a healthy arm was stalled: L {lag}, update {n}, joint {j + 1}, tau {tau_s:.4f} s, "
            f"noise {noise_deg:.5f}: cmd {cmd:.4f} deg, moved {moved:.4f} deg; fraction "
            f"{info['fraction']}, points {info['points'][j]}"
        )


@settings(max_examples=150, suppress_health_check=[HealthCheck.too_slow])
@given(
    random_motions(),
    st.sampled_from(LAGS),
    st.floats(0.01, 1.0),
    st.floats(0.0, 0.0005),
    st.integers(0, 2**32),
)
def test_an_arm_lagging_up_to_the_tracking_lag_is_never_stalled_on_random_paths(
    motion: tuple[list[Joints], dict], lag: int, share: float, noise_deg: float, seed: int
) -> None:
    """Random joint paths with up to three turns per joint, run by the loop's generator; ``L``
    from 2 to 14; the arm follows with a first-order lag ``tau = share x L x TICK_PERIOD_S`` (so
    never beyond the tracking lag) and reading noise up to +-0.0005 deg: never stalled. (The two
    strict expected failures of ruling 122's tests, now ordinary tests for these lags.)"""
    g, info = motion
    healthy_case(g, lag, share * lag * DT_S, noise_deg, seed, info)


@pytest.mark.parametrize("lag", [PROVISIONAL_L, 14])
def test_an_arm_lagging_beyond_the_tracking_lag_is_faulted_by_the_tracking_monitor(
    lag: int,
) -> None:
    """Ruling 125(a): lags beyond the tracking lag are not a healthy arm, and the stall monitor is
    not asked anything of them. The tracking monitor faults such an arm at speed: on ruling 122's
    turn run in 3 s while J1 leads with 60 deg, a follower with twice the tracking lag (0.42 s at
    ``L = 7``, 0.84 s at ``L = 14``) builds an error on J1 above ``1.0 + track_lag x v_lim`` and
    is faulted on the update the rule gives (the reference), while the target still moves; a
    follower at the tracking lag is not."""
    path = shaped_path(RULING_TURN, 60.0)
    fraction = fraction_for(path, 3.0)
    g = commanded(path, fraction)
    v_lim = run_limits(path, fraction).v_lim_deg_s
    assert v_lim[0] > 20.0, "precondition: at speed"
    lag_s = track_lag_s(lag)
    track = tuple(TRACK_MARGIN_DEG + lag_s * v for v in v_lim)
    slow = lagged(g, 2 * lag * DT_S)
    expected = tracking_reference(g, slow, track)
    assert expected is not None
    assert product_tracking(g, slow, track) == expected  # type: ignore[arg-type]
    assert expected < len(g) - 41, "faulted while the target still moves"
    healthy = lagged(g, lag_s)
    assert tracking_reference(g, healthy, track) is None
    assert product_tracking(g, healthy, track) is None  # type: ignore[arg-type]


# -- still catching what it must -----------------------------------------------------------------


@pytest.mark.parametrize("lag", [2, PROVISIONAL_L, 14])
@pytest.mark.parametrize("lead_deg", [0.0, 10.0])
@pytest.mark.parametrize("duration_s", DURATIONS_S)
def test_an_arm_that_does_not_move_at_all_is_stalled_within_the_bound(
    duration_s: float, lead_deg: float, lag: int
) -> None:
    g = ruling_run(duration_s, lead_deg)
    m = [g[0]] * len(g)
    expected = first(reference(g, m, lag))
    assert expected is not None
    assert first(product(g, m, lag)) == expected
    bound = stopped_bound(g, 0, lag)
    assert bound is not None
    assert expected[0] <= bound


def turn_tick(g: Sequence[Joints]) -> int:
    """The update at which J3's target is highest (where it turns back)."""
    return max(range(len(g)), key=lambda k: g[k][J3])


WHERE = ["before", "at", "just-after", "after", "mid-fall"]


def stop_tick(g: Sequence[Joints], where: str) -> int:
    k_turn = turn_tick(g)
    run_ticks = len(g) - 41
    return {
        "before": k_turn // 2,
        "at": k_turn,
        "just-after": k_turn + 3,
        "after": (k_turn + run_ticks) // 2 - run_ticks // 8,
        "mid-fall": (k_turn + run_ticks) // 2,
    }[where]


@pytest.mark.parametrize("lag", [2, PROVISIONAL_L, 14])
@pytest.mark.parametrize("duration_s", DURATIONS_S)
@pytest.mark.parametrize("where", WHERE)
def test_an_arm_that_stops_dead_part_way_is_caught_within_the_bound(
    duration_s: float, where: str, lag: int
) -> None:
    """J3 alone on ruling 122's turn; the arm follows with a lag of 0.1 s (half that at ``L = 2``)
    and stops dead before, at or after the turn. It is caught (stalled, J3), after it stopped and
    no later than the bound of the rule (module docstring: ruling 122's bound plus ``L``)."""
    g = ruling_run(duration_s, 0.0)
    k0 = stop_tick(g, where)
    m = lagged(g, min(0.1, lag * DT_S), frozen_from=k0)
    bound = stopped_bound(g, k0, lag)
    assert bound is not None, "precondition: the target travels on after the stop"
    found = first(product(g, m, lag))
    assert found is not None
    tick, joint = found
    assert joint == J3
    assert k0 < tick <= bound, (k0, tick, bound)
    assert found == first(reference(g, m, lag))


@pytest.mark.parametrize("lag", [PROVISIONAL_L, 14])
def test_the_worst_detection_time_of_a_stopped_arm_on_ruling_122s_turn(lag: int) -> None:
    """The worst case over the stops of the test above (every duration and place): the time from
    the arm's last change to the report, pinned so that a change either way shows. It is the stop
    before the turn of the 4 s run (last change at update 17), where J3's target moves at about
    0.3 deg/s and needs that long to travel 0.3 deg in a window's oldest 20 changes: 65 ticks
    (1.95 s) at ``L = 7`` and 72 ticks (2.16 s) at ``L = 14``, each exactly the bound; under
    ruling 122 it was 58 ticks (1.74 s), ``L`` fewer."""
    worst = (0, 0.0, "")
    for duration_s in DURATIONS_S:
        g = ruling_run(duration_s, 0.0)
        for where in WHERE:
            k0 = stop_tick(g, where)
            m = lagged(g, min(0.1, lag * DT_S), frozen_from=k0)
            found = first(product(g, m, lag))
            assert found is not None
            worst = max(worst, (found[0] - (k0 - 1), duration_s, where))
            if (duration_s, where) == (4.0, "before"):
                assert found[0] == stopped_bound(g, k0, lag)
                m0 = lagged(g, 0.1, frozen_from=k0)
                assert first(reference_122(g, m0)) == (found[0] - lag, J3)
    assert worst == ({PROVISIONAL_L: 65, 14: 72}[lag], 4.0, "before"), worst


@settings(max_examples=150, suppress_health_check=[HealthCheck.too_slow])
@given(
    random_motions(),
    st.sampled_from(LAGS),
    st.floats(0.05, 1.0),
    st.floats(0.0, 0.0005),
    st.integers(0, 2**32),
    st.floats(0.0, 1.0),
)
def test_an_arm_frozen_from_a_random_tick_is_stalled_within_the_bound(
    motion: tuple[list[Joints], dict],
    lag: int,
    share: float,
    noise_deg: float,
    seed: int,
    at: float,
) -> None:
    """The same paths; ``L`` from 2 to 14; a healthy follower (``tau`` up to ``L`` ticks) stops
    dead at update ``k0`` (a random point of the run). Stalled no later than the bound; the noise
    (at most 0.001 deg of change per tick, at most 0.034 deg over ``W <= 34`` changes) cannot hide
    it, 0.034 < 0.2 x 0.3. When the target never travels 0.3 deg in a window's oldest 20 changes
    after the stop, the rule promises nothing."""
    g, _ = motion
    k0 = 1 + int(at * (len(g) - 31))
    m = lagged(g, share * lag * DT_S, frozen_from=k0, noise_deg=noise_deg, seed=seed)
    bound = stopped_bound(g, k0, lag)
    if bound is None:
        return
    found = first(product(g, m, lag))
    assert found is not None, (k0, bound)
    assert found[0] <= bound, (k0, bound, found)


@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("lead_deg", [0.0, 10.0])
@pytest.mark.parametrize("duration_s", DURATIONS_S)
def test_an_arm_that_follows_at_10_percent_is_stalled_for_every_lag(
    duration_s: float, lead_deg: float, lag: int
) -> None:
    """Ruling 125(d): an arm that makes 10 % of every commanded change (below the steady-speed
    threshold of every ``L`` up to 14, 0.118) is stalled, turns included, where the reference
    says."""
    g = ruling_run(duration_s, lead_deg)
    m = share_of(g, 0.10)
    expected = first(reference(g, m, lag))
    assert expected is not None
    assert first(product(g, m, lag)) == expected


@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("lead_deg", [0.0, 10.0])
@pytest.mark.parametrize("duration_s", DURATIONS_S)
def test_an_arm_that_follows_at_15_percent_is_faulted_by_one_of_the_two_monitors(
    duration_s: float, lead_deg: float, lag: int
) -> None:
    """Ruling 125(d): an arm that makes 15 % of every commanded change is faulted by the stall
    monitor or by the tracking monitor (``track = 1.0 + track_lag x v_lim``, the widest
    ``track_lag`` that gives ``L``), no later than the update the tracking rule gives where the
    error grows past the threshold; where it never does (J3 alone: 0.85 x 2.09 deg against a
    threshold of more), the stall monitor faults it, as the reference says."""
    path = shaped_path(RULING_TURN, lead_deg)
    v_lim = run_limits(path, fraction_for(path, duration_s)).v_lim_deg_s
    g = ruling_run(duration_s, lead_deg)
    m = share_of(g, 0.15)
    track = tuple(TRACK_MARGIN_DEG + track_lag_s(lag) * v for v in v_lim)
    by_tracking = tracking_reference(g, m, track)
    by_stall = first(reference(g, m, lag))
    assert product_tracking(g, m, track) == by_tracking  # type: ignore[arg-type]
    assert first(product(g, m, lag)) == by_stall
    faulted = min(
        [n for n in (by_tracking, by_stall[0] if by_stall else None) if n is not None],
        default=None,
    )
    assert faulted is not None, "neither monitor faults an arm at 15 %"
    if by_tracking is not None:
        assert faulted <= by_tracking
    if lead_deg > 0.0:
        assert by_tracking is not None, "the error on the leading joint grows past the threshold"


@pytest.mark.parametrize("lag", [2, PROVISIONAL_L, 14])
@pytest.mark.parametrize("v_deg_s", [4.5, 18.0])
def test_an_arm_at_15_percent_of_a_steady_speed_is_faulted_on_the_tick_the_tracking_rule_gives(
    v_deg_s: float, lag: int
) -> None:
    """At a steady speed ``v`` from rest the error of an arm at 15 % is ``0.85 v t``; it passes
    ``1.0 + track_lag x v`` at the first update ``n`` with ``0.85 v n dt > 1 + track_lag v``, and
    the tracking fault comes ``TRACK_TICKS - 1`` updates later, which is when the tracking monitor
    faults it. The stall monitor faults it, at its first decision, only where 0.15 is below its
    steady-speed threshold (``L = 2``: 0.182), and not at all for ``L = 7`` (0.148) or ``L = 14``
    (0.118): that arm is the tracking monitor's (ruling 125(d))."""
    lag_s = track_lag_s(lag)
    threshold = TRACK_MARGIN_DEG + lag_s * v_deg_s
    over = next(n for n in range(1, 10_000) if 0.85 * v_deg_s * n * DT_S > threshold)
    assert 0.85 * v_deg_s * over * DT_S - threshold > 1e-6, "precondition: clear of the edge"
    expected = over + TRACK_TICKS - 1
    g = [(0.0, 0.0, v_deg_s * DT_S * k, 0.0, 0.0, 0.0) for k in range(expected + 60)]
    m = share_of(g, 0.15)
    track = (TRACK_MARGIN_DEG, TRACK_MARGIN_DEG, threshold, *(TRACK_MARGIN_DEG,) * 3)
    by_tracking = product_tracking(g, m, track)  # type: ignore[arg-type]
    by_stall = first(product(g, m, lag))
    assert by_tracking == expected
    below_threshold = 0.2 * WINDOW / (WINDOW + lag) > 0.15
    assert below_threshold is (lag == 2)
    assert by_stall == ((WINDOW + lag, J3) if below_threshold else None)
    assert by_stall == first(reference(g, m, lag))


def dyadic_below(x: Fraction, bits: int = 40) -> float:
    """The largest multiple of ``2**-bits`` below ``x`` (> 0, not itself such a multiple)."""
    out = Fraction(math.floor(x * 2**bits), 2**bits)
    assert out < x
    return float(out)


@pytest.mark.parametrize("lag", [PROVISIONAL_L, 14])
def test_the_steady_speed_share_below_which_an_arm_is_stalled(lag: int) -> None:
    """Ruling 125(d): at a steady speed an arm making a share ``f`` of every commanded change is
    stalled exactly when ``f < 0.2 x 20 / W`` (4/27 = 0.148 at ``L = 7``, 4/34 = 0.118 at
    ``L = 14``). The target moves 2**-6 deg per tick (0.52 deg/s; 0.3125 deg in 20 changes); the
    arm's step is the multiple of 2**-40 just below, and the one just above, ``f`` of it (every
    position exact): stalled at every decision below, never above. The ruling's 15 % lies above
    the threshold at ``L = 7`` and 10 % below it at ``L = 14``."""
    span = WINDOW + lag
    share = Fraction(4, span)
    assert round(float(share), 3) == {PROVISIONAL_L: 0.148, 14: 0.118}[lag]
    step = 2.0**-6
    below = dyadic_below(share * Fraction(step))
    above = below + 2.0**-40
    assert Fraction(above) > share * Fraction(step), "precondition"
    ticks = span + 60
    g = [(0.0, 0.0, step * k, 0.0, 0.0, 0.0) for k in range(ticks)]
    for arm_step, stalled in ((below, True), (above, False)):
        m = [(0.0, 0.0, arm_step * k, 0.0, 0.0, 0.0) for k in range(ticks)]
        expected = [None] * span + ([J3] * (ticks - span) if stalled else [None] * (ticks - span))
        assert reference(g, m, lag) == expected, arm_step
        assert product(g, m, lag) == expected, arm_step
    assert 0.10 < float(share) < 0.15


def constant_speed(v_deg_s: float, ticks: int = 80) -> list[Joints]:
    return [(0.0, 0.0, v_deg_s * DT_S * k, 0.0, 0.0, 0.0) for k in range(ticks)]


@pytest.mark.parametrize("lag", [PROVISIONAL_L, 14])
@pytest.mark.parametrize("v_deg_s", [0.6, 1.0, 4.5, 18.0])
def test_a_stalled_arm_with_reading_noise_of_0_002_deg_per_tick_is_still_stalled(
    v_deg_s: float, lag: int
) -> None:
    """The arm does not move; its reading carries noise whose tick-to-tick change is at most
    0.002 deg (alternating +-0.001, the worst case, and uniform in +-0.001). Stalled at the first
    decision (update ``W``) and at every one after, from 0.6 deg/s of commanded speed up (0.36 deg
    in the oldest 20 changes; the limit there is 0.00267 deg at ``L = 7``, 0.00212 at
    ``L = 14``)."""
    g = constant_speed(v_deg_s)
    span = WINDOW + lag
    alternating = [(0.0, 0.0, 0.001 * (-1) ** k, 0.0, 0.0, 0.0) for k in range(len(g))]
    rng = random.Random(125)
    uniform = [(0.0, 0.0, rng.uniform(-0.001, 0.001), 0.0, 0.0, 0.0) for _ in range(len(g))]
    for m in (alternating, uniform):
        assert product(g, m, lag) == [None] * span + [J3] * (len(g) - span)


@pytest.mark.parametrize("lag", [PROVISIONAL_L, 14])
@pytest.mark.parametrize("v_deg_s", [0.6, 1.0, 4.5, 18.0])
def test_the_noise_up_to_which_a_stalled_arm_is_caught(v_deg_s: float, lag: int) -> None:
    """The rule's sensitivity to noise on a stalled arm (module docstring): with a reading that
    alternates by ``d`` every tick, a stalled arm is caught while ``W d < 0.2 cmd`` and missed from
    there on; ``d`` 1 % on either side of ``0.2 cmd / W``. At 0.6 deg/s (``cmd`` 0.36 deg) the
    limit is 0.00267 deg per tick at ``L = 7`` and 0.00212 at ``L = 14`` (0.0036 under ruling
    122)."""
    g = constant_speed(v_deg_s)
    span = WINDOW + lag
    cmd = float(sum(Fraction(abs(b[J3] - a[J3])) for a, b in itertools.pairwise(g[: WINDOW + 1])))
    limit = 0.2 * cmd / span
    assert limit == pytest.approx(0.12 * v_deg_s / span, rel=1e-9)
    if v_deg_s == 0.6:
        assert round(limit, 5) == {PROVISIONAL_L: 0.00267, 14: 0.00212}[lag]
    for d, caught in ((0.99 * limit, True), (1.01 * limit, False)):
        m = [(0.0, 0.0, d / 2 * (-1) ** k, 0.0, 0.0, 0.0) for k in range(len(g))]
        result = first(product(g, m, lag))
        assert (result is not None) is caught, (d, result)
        assert result == first(reference(g, m, lag))
        if caught:
            assert result == (span, J3)


# -- exactness over a very long motion -----------------------------------------------------------


def test_after_100000_ticks_the_decision_equals_the_reference_on_the_window() -> None:
    """100,000 updates in blocks of random regimes: ordinary steps, steps with the arm at about
    the ratio of the command (decisions on a knife's edge), positions of a few units of the
    smallest denormal, positions alternating near +-1e300, and stillness; ``L = 7``. At every
    update the monitor's decision equals the reference's, computed from scratch on the window
    (``cmd`` over its oldest 20 changes, ``moved`` over all 27) with exact integers. A running sum
    in floats, or one that loses a term or moves a term between the two spans at the wrong
    update, would part from it."""
    lag = PROVISIONAL_L
    span = WINDOW + lag
    rng = random.Random(1250)
    mon = StallMonitor(lag_ticks=lag)
    g = [0.0] * 6
    m = [0.0] * 6
    previous: tuple[list[float], list[float]] | None = None
    cmd_terms: list[list[int]] = []
    moved_terms: list[list[int]] = []
    counts = {"stalled": 0, "not": 0}
    regime = "normal"
    for n in range(100_000):
        if n % 250 == 0:
            regime = rng.choice(["normal", "edge", "denormal", "huge", "still"])
            if regime != "huge":
                g = [rng.uniform(-10.0, 10.0) for _ in range(6)]
                m = [x + rng.uniform(-0.1, 0.1) for x in g]
        for j in range(6):
            if regime == "normal":
                step = rng.uniform(-0.05, 0.05)
                g[j] += step
                m[j] += step * rng.uniform(-1.5, 1.5)
            elif regime == "edge":
                step = rng.uniform(0.001, 0.05) * rng.choice([1, -1])
                g[j] += step
                m[j] += step * 0.2 * (WINDOW / span) * (1.0 + rng.uniform(-1e-12, 1e-12))
            elif regime == "denormal":
                g[j] = rng.randint(-1000, 1000) * 5e-324
                m[j] = rng.randint(-3, 3) * 5e-324
            elif regime == "huge":
                g[j] = rng.choice([1, -1]) * rng.uniform(1e299, 1e300)
                m[j] = rng.choice([1, -1, 0]) * rng.uniform(1e299, 1e300)
            else:
                m[j] += rng.uniform(-1e-6, 1e-6)
        gt = tuple(g)
        mt = tuple(m)
        if previous is not None:
            cmd_terms.append([exact_units(abs(gt[j] - previous[0][j])) for j in range(6)])
            moved_terms.append([exact_units(abs(mt[j] - previous[1][j])) for j in range(6)])
            if len(cmd_terms) > span:
                cmd_terms.pop(0)
                moved_terms.pop(0)
        previous = (list(gt), list(mt))
        expected = None
        if len(cmd_terms) == span:
            for j in range(6):
                cmd = sum(row[j] for row in cmd_terms[:WINDOW])
                moved = sum(row[j] for row in moved_terms)
                if cmd >= MIN_TRAVEL_UNITS and moved * RATIO_DEN < RATIO_NUM * cmd:
                    expected = j
                    break
            counts["stalled" if expected is not None else "not"] += 1
        result = mon.update(gt, mt)  # type: ignore[arg-type]
        assert result == expected, (n, regime, result, expected)
    assert min(counts.values()) > 10_000, counts
