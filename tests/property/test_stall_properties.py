"""The stall monitor compares path lengths (motion.md 10; BOARD.md ruling 122(a)), over motions.

Every expected result comes from a reference written here from the text of `motion.md` 10, not
from the product's arithmetic: over the last `STALL_WINDOW_TICKS` changes, `cmd` is the plain sum
of `|g[k] - g[k-1]|` and `moved` the same for the measured angle, both summed exactly (each float
term as the exact rational it is); a joint is stalled when `cmd >= 0.3` and `moved < 0.2 * cmd`
(the parameters as the doubles 0.3 and 0.2). The old rule of Phase 3 is written here too, as the
net change over the window in the commanded direction, to show where the two agree (one-way
motion) and where the old one was wrong (a joint that turns back).

Commanded motions are made the way the loop makes them: a joint path through `path_limits` and
the run profile (`motion.md` 5.3, 5.4; `PLAN_SPEED_FACTOR`, the curvature term included), sampled
once per tick. The arm models are this tester's: a pure delay, a first-order lag (time constant
`tau`), an arm that stops dead, one that follows at a share of the commanded rate, and reading
noise. All of it is pure and deterministic; nothing here reads a clock or opens a socket.

Quantities derived for these tests (from the rule, not from the product):

- **A stopped arm.** An arm frozen at tick `k0` has `moved == 0` in every window that starts at or
  after `k0`, so it is caught no later than the first tick `n >= k0 + 20` at which the target's
  path length over the window is at least 0.3 deg (at 0.5 deg/s or more of commanded speed that is
  `k0 + 20`). Reading noise whose tick-to-tick change is at most `d` adds at most `20 d` to
  `moved`.
- **Noise on a stalled arm.** With every tick-to-tick change of the reading at most `d`, a stalled
  arm is caught as long as `20 d < 0.2 cmd`, i.e. `d < cmd / 100`: at the minimum armed travel
  (0.3 deg in 0.6 s, 0.5 deg/s) that is 0.003 deg per tick, at `v` deg/s it is `0.006 v`. The old
  rule saw only the net change of the noise over the window (at most twice its amplitude): an
  alternating noise never hid a stall from it.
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
from backend.control.path import JointPath, path_limits, path_metrics
from backend.control.profile import PathProfile, profile_duration_s
from backend.safety.monitors import (
    STALL_MIN_TRAVEL_DEG,
    STALL_RATIO,
    STALL_WINDOW_TICKS,
    StallMonitor,
)

Joints = tuple[float, float, float, float, float, float]

DT_S = 0.030
WINDOW = 20
JOINT_CAP_DEG_S = 36.0
J3 = 2  # the joint that turns back in ruling 122's case (Python index)

# Exact values: every finite double is a whole number of units of 2**-1074.
SCALE = 1 << 1074
MIN_TRAVEL = Fraction(0.3)
RATIO = Fraction(0.2)


def test_the_constants_of_motion_md_2() -> None:
    assert (STALL_WINDOW_TICKS, STALL_MIN_TRAVEL_DEG, STALL_RATIO) == (WINDOW, 0.3, 0.2)
    assert PLAN_SPEED_FACTOR == 0.95


# -- the references ------------------------------------------------------------------------------


def exact_units(x: float) -> int:
    """``x`` (finite, >= 0) as the whole number of units of 2**-1074 it is."""
    numerator, denominator = x.as_integer_ratio()
    return numerator * (SCALE // denominator)


MIN_TRAVEL_UNITS = exact_units(0.3)
RATIO_NUM, RATIO_DEN = (0.2).as_integer_ratio()


def reference_new(g: Sequence[Joints], m: Sequence[Joints]) -> list[int | None]:
    """motion.md 10 as it now stands, recomputed from scratch for every update of the series."""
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


def reference_old(g: Sequence[Joints], m: Sequence[Joints]) -> list[int | None]:
    """The Phase 3 rule: net change over the window, the arm's taken in the commanded direction
    (the ratio compared exactly, as motion.md's numbers are meant, not rounded by a float
    product)."""
    out: list[int | None] = []
    for n in range(len(g)):
        found = None
        if n >= WINDOW:
            for j in range(6):
                cmd = g[n][j] - g[n - WINDOW][j]
                if abs(cmd) < 0.3:
                    continue
                moved = (m[n][j] - m[n - WINDOW][j]) * math.copysign(1.0, cmd)
                if Fraction(moved) < RATIO * Fraction(abs(cmd)):  # compared exactly
                    found = j
                    break
        out.append(found)
    return out


def product(g: Sequence[Joints], m: Sequence[Joints]) -> list[int | None]:
    mon = StallMonitor()
    return [mon.update(a, b) for a, b in zip(g, m, strict=True)]


def first(results: Sequence[int | None]) -> tuple[int, int] | None:
    """(tick, joint) of the first fault, or None."""
    for n, j in enumerate(results):
        if j is not None:
            return n, j
    return None


def window_cmd_units(g: Sequence[Joints]) -> list[list[int]]:
    """Per update, per joint, the target's exact path length over the window (0 before full)."""
    terms = [[0] * 6] + [
        [exact_units(abs(g[k][j] - g[k - 1][j])) for j in range(6)] for k in range(1, len(g))
    ]
    out = []
    for n in range(len(g)):
        if n < WINDOW:
            out.append([0] * 6)
        else:
            out.append([sum(terms[k][j] for k in range(n - 19, n + 1)) for j in range(6)])
    return out


def stopped_bound(g: Sequence[Joints], k0: int) -> int | None:
    """The first update ``n >= k0 + 20`` at which some joint's target travelled at least 0.3 deg
    of path in the window: an arm frozen from ``k0`` on must be caught by then."""
    for n, row in enumerate(window_cmd_units(g)):
        if n >= k0 + WINDOW and max(row) >= MIN_TRAVEL_UNITS:
            return n
    return None


# -- commanded motions and arms ------------------------------------------------------------------


def commanded(path: JointPath, fraction: float, *, hold_ticks: int = 40) -> list[Joints]:
    """The generator's target at every tick of the run (from the start sample), as the loop makes
    it (motion.md 5.3 and 5.4), then held for ``hold_ticks``."""
    metrics = path_metrics(path, tool_travel_mm=(0.0,) * (len(path.samples) - 1))
    limits = path_limits(
        metrics,
        speed_fraction=fraction,
        joint_caps_deg_s=(JOINT_CAP_DEG_S,) * 6,
        tool_cap_mm_s=None,
        factor=PLAN_SPEED_FACTOR,
    )
    profile = PathProfile(path.length, limits)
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
    metrics = path_metrics(path, tool_travel_mm=(0.0,) * (len(path.samples) - 1))

    def duration(f: float) -> float:
        limits = path_limits(
            metrics,
            speed_fraction=f,
            joint_caps_deg_s=(JOINT_CAP_DEG_S,) * 6,
            tool_cap_mm_s=None,
            factor=PLAN_SPEED_FACTOR,
        )
        return profile_duration_s(path.length, limits)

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


def delayed(g: Sequence[Joints], delay_s: float) -> list[Joints]:
    """The arm reads the target ``delay_s`` late (linear between ticks; at rest before it)."""
    out = []
    for k in range(len(g)):
        t = k - delay_s / DT_S
        if t <= 0.0:
            out.append(g[0])
            continue
        i = min(int(t), len(g) - 1)
        f = t - i
        nxt = g[min(i + 1, len(g) - 1)]
        out.append(tuple(g[i][j] + f * (nxt[j] - g[i][j]) for j in range(6)))  # type: ignore[misc]
    return out


def lagged(
    g: Sequence[Joints],
    tau_s: float,
    *,
    frozen_from: int | None = None,
    noise_deg: float = 0.0,
    seed: int = 0,
) -> list[Joints]:
    """A first-order follower of the previous tick's target (time constant ``tau_s``), frozen from
    update ``frozen_from`` on if given, its reading carrying uniform noise of +-``noise_deg``."""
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


ARMS: dict[str, Callable[[Sequence[Joints]], list[Joints]]] = {
    "delay 0.1 s": lambda g: delayed(g, 0.1),
    "delay 0.2 s": lambda g: delayed(g, 0.2),
    "lag 0.1 s": lambda g: lagged(g, 0.1),
    "lag 0.2 s": lambda g: lagged(g, 0.2),
    "lag 0.4 s": lambda g: lagged(g, 0.4),
}


# -- one-way motion: the old rule's result -------------------------------------------------------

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


@settings(max_examples=300, suppress_health_check=[HealthCheck.too_slow])
@given(one_way_motions())
def test_for_one_way_motion_the_new_rule_gives_the_old_rules_result(
    motion: tuple[list[Joints], list[Joints]],
) -> None:
    """Ruling 122(a): "for a joint that moves one way it is the same rule". Command and arm move
    each joint one way (the same way; a step the arm does not take is a step of 0), on a dyadic
    grid so that every difference is exact; at every update the monitor returns what the old
    rule (net change in the commanded direction) returns."""
    g, m = motion
    assert product(g, m) == reference_old(g, m)


# -- a joint that turns back ---------------------------------------------------------------------

DURATIONS_S = (1.0, 1.5, 2.0, 3.0, 4.0)


@pytest.mark.parametrize("lead_deg", [0.0, 10.0, 15.0])
@pytest.mark.parametrize("duration_s", DURATIONS_S)
def test_a_healthy_arm_is_never_stalled_where_a_joint_turns_back(
    duration_s: float, lead_deg: float
) -> None:
    """Ruling 122(a)'s case: J3 rises 0.31 deg, turns and falls 2.4 deg, over 1 to 4 s (alone, or
    while J1 leads with 10 or 15 deg); the arm trails by a pure delay of 0.1 or 0.2 s or by a
    first-order lag of 0.1, 0.2 or 0.4 s. No fault at any update, and the reference agrees.

    One exception, a finding of these tests (reported with T6.8b-tests), not a defect of the
    product: the shortest of these motions (1 s, J1 leading 15 deg) with the 0.4 s lag is stalled
    at the first decision (update 20, J3): the arm has made 0.21 deg of the target's 1.16 deg of
    path (0.18 of it) because it has hardly started; the old rule faulted it too. The set of
    stalled arms is asserted, so a change either way shows.

    The old rule would have faulted: for every motion of 2 s or less it faults the arm that is
    0.2 s late (the ruling's reason), on J3, near the turn."""
    path = shaped_path(RULING_TURN, lead_deg)
    g = commanded(path, fraction_for(path, duration_s))
    assert abs((len(g) - 41) * DT_S - duration_s) <= 0.05, "precondition: the run's duration"
    stalled_arms = {"lag 0.4 s"} if (duration_s, lead_deg) == (1.0, 15.0) else set()
    old_faults = {}
    stalled = set()
    for name, arm in ARMS.items():
        m = arm(g)
        found = first(product(g, m))
        assert found == first(reference_new(g, m)), name
        old_faults[name] = first(reference_old(g, m))
        if found is not None:
            stalled.add(name)
            assert found == old_faults[name], name  # the old rule faulted it as well
    assert stalled == stalled_arms, stalled
    if duration_s <= 2.0:
        late = old_faults["delay 0.2 s"]
        assert late is not None, old_faults
        assert late[1] == J3, old_faults


def test_a_sharp_turn_at_the_fastest_speed_its_curvature_allows() -> None:
    """The sharpest turn a path can hold: J3 rises 0.31 deg and falls 2.4 deg with a corner
    between two samples (no smooth turn), at speed fraction 1, where the curvature term of
    motion.md 5.3 sets the speed. No arm of the set is stalled."""

    def kink(u: float) -> float:
        r = 0.31 / 2.71
        return 0.31 * u / r if u <= r else 0.31 - 2.4 * (u - r) / (1 - r)

    path = shaped_path(kink, 0.0)
    g = commanded(path, 1.0)
    for name, arm in ARMS.items():
        assert first(product(g, arm(g))) is None, name


def several_turns(u: float) -> float:
    return 0.8 * math.sin(2.0 * math.pi * 1.5 * u)  # three turns


@pytest.mark.parametrize(
    ("shape", "lead_deg", "duration_s", "stalled_arms"),
    [
        (several_turns, 0.0, 3.0, set()),
        (several_turns, 15.0, 4.0, set()),
        (turn(0.01, 24.0), 10.0, 2.0, {"delay 0.2 s"}),  # turns at u = 0.0004: the very start
        (turn(0.2, 3.0), 10.0, 1.5, set()),  # turns at u = 0.11
        (turn(2.4, 0.001), 10.0, 2.0, set()),  # turns 0.001 deg before the end: the very end
        (turn(0.31, 0.05), 10.0, 1.5, set()),  # rises 0.31, turns late, falls 0.05 deg at the end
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
    shape: Callable[[float], float], lead_deg: float, duration_s: float, stalled_arms: set[str]
) -> None:
    """No arm of the set is stalled, with one exception that is a finding of these tests, not of
    ruling 122 (reported with T6.8b-tests): on the turn at the very start J3 leads (24 deg), and
    its target starts very gently (the path's slope is nearly 0 at the turn, and the profile
    starts with a jerk limit), so at the first decision (update 20) the target has moved 1.22 deg
    and an arm 0.2 s late only 0.21 deg (0.17 of it). The old rule faulted it as well: one-way
    motion, the same rule. The set of arms stalled is asserted, so a change either way shows."""
    path = shaped_path(shape, lead_deg)
    g = commanded(path, fraction_for(path, duration_s))
    stalled = set()
    for name, arm in ARMS.items():
        m = arm(g)
        found = first(product(g, m))
        assert found == first(reference_new(g, m)), name
        if found is not None:
            stalled.add(name)
            assert found == first(reference_old(g, m)), name  # not new with ruling 122
    assert stalled == stalled_arms


def test_finding_a_joint_that_rests_and_then_starts_briskly_stalls_an_arm_0_07_s_behind() -> None:
    """A finding of these tests, against the rule as specified (old and new alike; reported with
    T6.8b-tests). J6 rests for the first half of the path and then moves 3 deg; at speed
    fraction 1 its target starts at up to 80 deg/s^2 (the curvature term's bound) and covers
    0.34 deg in four ticks. The monitor is armed the moment the window holds 0.3 deg of command,
    when an arm following with a first-order lag of 0.07 s (or more) has made less than 20 % of
    it: stalled at update 21, on J6, by both rules. With a lag of 0.05 s it is not."""
    samples = tuple(
        tuple(cosine_through((0.0, 0.0, 3.0), i / 60) if j == 5 else 0.0 for j in range(6))
        for i in range(61)
    )
    g = commanded(JointPath(samples=samples), 1.0)  # type: ignore[arg-type]
    assert first(product(g, lagged(g, 0.05))) is None
    for tau_s in (0.07, 0.1, 0.15):
        m = lagged(g, tau_s)
        assert first(product(g, m)) == (21, 5)
        assert first(reference_new(g, m)) == (21, 5)
        assert first(reference_old(g, m)) == (21, 5)


# -- still catching what it must -----------------------------------------------------------------


@pytest.mark.parametrize("lead_deg", [0.0, 10.0])
@pytest.mark.parametrize("duration_s", DURATIONS_S)
def test_an_arm_that_does_not_move_at_all_is_stalled_when_the_reference_says(
    duration_s: float, lead_deg: float
) -> None:
    path = shaped_path(RULING_TURN, lead_deg)
    g = commanded(path, fraction_for(path, duration_s))
    m = [g[0]] * len(g)
    expected = first(reference_new(g, m))
    assert expected is not None
    assert first(product(g, m)) == expected
    assert expected[0] <= stopped_bound(g, 0)  # type: ignore[operator]


def turn_tick(g: Sequence[Joints]) -> int:
    """The update at which J3's target is highest (where it turns back)."""
    return max(range(len(g)), key=lambda k: g[k][J3])


@pytest.mark.parametrize("duration_s", DURATIONS_S)
@pytest.mark.parametrize("where", ["before", "at", "just-after", "after", "mid-fall"])
def test_an_arm_that_stops_dead_part_way_is_caught_within_the_bound(
    duration_s: float, where: str
) -> None:
    """J3 alone on ruling 122's turn; the arm follows with a lag of 0.1 s and stops dead before,
    at or after the turn. It is caught (stalled, J3), after it stopped and no later than the
    bound of the rule (module docstring: the first update at or after ``k0 + 20`` with 0.3 deg of
    commanded path in the window)."""
    path = shaped_path(RULING_TURN, 0.0)
    g = commanded(path, fraction_for(path, duration_s))
    k_turn = turn_tick(g)
    run_ticks = len(g) - 41
    k0 = {
        "before": k_turn // 2,
        "at": k_turn,
        "just-after": k_turn + 3,
        "after": (k_turn + run_ticks) // 2 - run_ticks // 8,
        "mid-fall": (k_turn + run_ticks) // 2,
    }[where]
    m = lagged(g, 0.1, frozen_from=k0)
    bound = stopped_bound(g, k0)
    assert bound is not None, "precondition: the target travels on after the stop"
    found = first(product(g, m))
    assert found is not None
    tick, joint = found
    assert joint == J3
    assert k0 < tick <= bound, (k0, tick, bound)
    assert found == first(reference_new(g, m))


@pytest.mark.parametrize("lead_deg", [0.0, 10.0])
@pytest.mark.parametrize("duration_s", DURATIONS_S)
def test_an_arm_that_follows_at_15_percent_of_the_commanded_rate_is_stalled(
    duration_s: float, lead_deg: float
) -> None:
    """The arm makes 15 % of every commanded change (below the ratio of 20 %), turns included."""
    path = shaped_path(RULING_TURN, lead_deg)
    g = commanded(path, fraction_for(path, duration_s))
    m = [tuple(g[0][j] + 0.15 * (q[j] - g[0][j]) for j in range(6)) for q in g]
    expected = first(reference_new(g, m))
    assert expected is not None
    assert first(product(g, m)) == expected


def constant_speed(v_deg_s: float, ticks: int = 60) -> list[Joints]:
    return [(0.0, 0.0, v_deg_s * DT_S * k, 0.0, 0.0, 0.0) for k in range(ticks)]


@pytest.mark.parametrize("v_deg_s", [0.6, 1.0, 4.5, 18.0])
def test_a_stalled_arm_with_reading_noise_of_0_002_deg_per_tick_is_still_stalled(
    v_deg_s: float,
) -> None:
    """The arm does not move; its reading carries noise whose tick-to-tick change is at most
    0.002 deg (alternating +-0.001, the worst case, and uniform in +-0.001). Stalled at update 20
    from 0.6 deg/s of commanded speed (0.36 deg in the window) up."""
    g = constant_speed(v_deg_s)
    alternating = [(0.0, 0.0, 0.001 * (-1) ** k, 0.0, 0.0, 0.0) for k in range(len(g))]
    rng = random.Random(122)
    uniform = [(0.0, 0.0, rng.uniform(-0.001, 0.001), 0.0, 0.0, 0.0) for _ in range(len(g))]
    for m in (alternating, uniform):
        assert first(product(g, m)) == (WINDOW, J3)
        assert product(g, m)[WINDOW:] == [J3] * (len(g) - WINDOW)


@pytest.mark.parametrize("v_deg_s", [0.6, 1.0, 4.5, 18.0])
def test_the_noise_up_to_which_a_stalled_arm_is_caught(v_deg_s: float) -> None:
    """The path-length rule's sensitivity to noise on a stalled arm (module docstring): with a
    reading that alternates by ``d`` every tick, a stalled arm is caught while ``20 d < 0.2 cmd``,
    and missed from there on. ``d`` 1 % on either side of ``cmd / 100``."""
    g = constant_speed(v_deg_s)
    cmd = float(sum(Fraction(abs(b[J3] - a[J3])) for a, b in itertools.pairwise(g[1:22])))
    limit = cmd / 100.0
    for d, caught in ((0.99 * limit, True), (1.01 * limit, False)):
        m = [(0.0, 0.0, d / 2 * (-1) ** k, 0.0, 0.0, 0.0) for k in range(len(g))]
        result = first(product(g, m))
        assert (result is not None) is caught, (d, result)
        assert result == first(reference_new(g, m))
    assert reference_old(g, m) == [None] * WINDOW + [J3] * (len(g) - WINDOW)  # the old rule saw it


# -- exactness over a very long motion -----------------------------------------------------------


def test_after_100000_ticks_the_decision_equals_the_reference_on_the_window() -> None:
    """100,000 updates in blocks of random regimes: ordinary steps, steps with the arm at about
    the ratio of the command (decisions on a knife's edge), positions of a few units of the
    smallest denormal, positions alternating near +-1e300, and stillness. At every update the
    monitor's decision equals the reference's, computed from scratch on the window with exact
    integers (each term as units of 2**-1074). A running sum in floats, or one that loses a term,
    would part from it after the huge values have left the window."""
    rng = random.Random(1220)
    mon = StallMonitor()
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
                m[j] += step * 0.2 * (1.0 + rng.uniform(-1e-12, 1e-12))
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
            if len(cmd_terms) > WINDOW:
                cmd_terms.pop(0)
                moved_terms.pop(0)
        previous = (list(gt), list(mt))
        expected = None
        if len(cmd_terms) == WINDOW:
            for j in range(6):
                cmd = sum(row[j] for row in cmd_terms)
                moved = sum(row[j] for row in moved_terms)
                if cmd >= MIN_TRAVEL_UNITS and moved * RATIO_DEN < RATIO_NUM * cmd:
                    expected = j
                    break
            counts["stalled" if expected is not None else "not"] += 1
        result = mon.update(gt, mt)  # type: ignore[arg-type]
        assert result == expected, (n, regime, result, expected)
    assert min(counts.values()) > 10_000, counts


# -- property: random paths with random turns ----------------------------------------------------


def cosine_through(points: Sequence[float], u: float) -> float:
    """A smooth curve through ``points`` at even spacing of ``u`` (zero slope at each point), so
    a joint turns back wherever the points do."""
    k = len(points) - 1
    x = u * k
    i = min(int(x), k - 1)
    w = (1.0 - math.cos(math.pi * (x - i))) / 2.0
    return points[i] + (points[i + 1] - points[i]) * w


@st.composite
def random_motions(draw: st.DrawFn) -> tuple[list[Joints], dict[str, float]]:
    points = [
        [0.0, *draw(st.lists(st.floats(-6.0, 6.0), min_size=1, max_size=4))] for _ in range(6)
    ]
    segments = 60
    samples = tuple(
        tuple(cosine_through(points[j], i / segments) for j in range(6))
        for i in range(segments + 1)
    )
    path = JointPath(samples=samples)  # type: ignore[arg-type]
    metrics = path_metrics(path, tool_travel_mm=(0.0,) * segments)
    if metrics.d_deg < 1e-3:
        points[0][-1] = 3.0
        samples = tuple(
            tuple(cosine_through(points[j], i / segments) for j in range(6))
            for i in range(segments + 1)
        )
        path = JointPath(samples=samples)  # type: ignore[arg-type]
    fraction = draw(st.floats(0.05, 1.0))
    g = commanded(path, fraction, hold_ticks=30)
    return g, {"fraction": fraction, "points": points}  # type: ignore[dict-item]


def healthy_case(
    g: list[Joints], tau_s: float, noise_deg: float, seed: int, info: dict[str, float]
) -> None:
    m = lagged(g, tau_s, noise_deg=noise_deg, seed=seed)
    found = first(product(g, m))
    if found is not None:
        n, j = found
        cmd = float(sum(Fraction(abs(g[k][j] - g[k - 1][j])) for k in range(n - 19, n + 1)))
        moved = float(sum(Fraction(abs(m[k][j] - m[k - 1][j])) for k in range(n - 19, n + 1)))
        speed = max(abs(g[k][j] - g[k - 1][j]) for k in range(1, len(g))) / DT_S
        lag_err = max(abs(g[k][j] - m[k][j]) for k in range(n + 1))
        raise AssertionError(
            f"a healthy arm was stalled: update {n} (t = {n * DT_S:.2f} s of "
            f"{len(g) * DT_S:.2f} s), joint {j + 1}, tau {tau_s:.3f} s, noise {noise_deg:.5f}: "
            f"cmd {cmd:.4f} deg, moved {moved:.4f} deg ({moved / cmd:.3f} of it) in the window; "
            f"the joint's top speed {speed:.2f} deg/s, its tracking error so far at most "
            f"{lag_err:.3f} deg; fraction {info['fraction']}, points {info['points'][j]}; "
            f"target in the window {[round(g[k][j], 4) for k in range(n - 19, n + 1)]}"
        )


FINDING = pytest.mark.xfail(
    strict=True,
    reason=(
        "finding of T6.8b-tests: a joint that rests and then starts briskly mid-path is stalled "
        "with an arm lagging 0.07 s or more (test_finding_a_joint_that_rests_...); the rule as "
        "specified, old and new alike"
    ),
)


@FINDING
@settings(max_examples=120, suppress_health_check=[HealthCheck.too_slow])
@given(
    random_motions(),
    st.floats(0.02, 0.15),
    st.floats(0.0, 0.0005),
    st.integers(0, 2**32),
)
def test_an_arm_lagging_up_to_0_15_s_is_never_stalled_on_random_paths_with_turns(
    motion: tuple[list[Joints], dict[str, float]], tau_s: float, noise_deg: float, seed: int
) -> None:
    """Random joint paths through up to five points per joint (so with up to three turns each),
    run at a random speed fraction of a 36 deg/s cap by the loop's generator; the arm follows
    with a first-order lag up to 0.15 s (motion.md 10: "about 0.1 to 0.15 s behind") and reading
    noise up to +-0.0005 deg. The claim: never stalled. It does not hold (hence the strict
    expected failure, which turns into a failure the day the claim holds): hypothesis finds a
    joint that rests for half the path and then starts briskly, the case pinned by
    ``test_finding_a_joint_that_rests_and_then_starts_briskly_stalls_an_arm_0_07_s_behind``."""
    g, info = motion
    healthy_case(g, tau_s, noise_deg, seed, info)


@FINDING
@settings(max_examples=120, suppress_health_check=[HealthCheck.too_slow])
@given(
    random_motions(),
    st.floats(0.15, 0.4),
    st.floats(0.0, 0.0005),
    st.integers(0, 2**32),
)
def test_an_arm_lagging_up_to_0_4_s_is_never_stalled_on_random_paths_with_turns(
    motion: tuple[list[Joints], dict[str, float]], tau_s: float, noise_deg: float, seed: int
) -> None:
    """The same family with a lag from 0.15 s up to 0.4 s (the upper bound of `TRACK_LAG_S` that
    section 16 allows). The claim of the task: never stalled. See the report of T6.8b-tests: it
    does not hold for this family; the counter-example is a joint that rests and then starts
    briskly mid-path, before the slow arm has answered."""
    g, info = motion
    healthy_case(g, tau_s, noise_deg, seed, info)


@settings(max_examples=150, suppress_health_check=[HealthCheck.too_slow])
@given(
    random_motions(),
    st.floats(0.02, 0.4),
    st.floats(0.0, 0.0005),
    st.integers(0, 2**32),
    st.floats(0.0, 1.0),
)
def test_an_arm_frozen_from_a_random_tick_is_stalled_within_the_bound(
    motion: tuple[list[Joints], dict[str, float]],
    tau_s: float,
    noise_deg: float,
    seed: int,
    at: float,
) -> None:
    """The same paths; the arm stops dead at update ``k0`` (a random point of the run). Bound
    (module docstring): stalled no later than the first update at or after ``k0 + 20`` at which
    some joint's target has travelled 0.3 deg of path in the window; the noise (at most 0.001 deg
    of change per tick, so at most 0.02 deg in a window) cannot hide it, 0.02 < 0.2 x 0.3. When
    the target never travels 0.3 deg in a window after the stop, the rule promises nothing."""
    g, _ = motion
    k0 = 1 + int(at * (len(g) - 31))
    m = lagged(g, tau_s, frozen_from=k0, noise_deg=noise_deg, seed=seed)
    bound = stopped_bound(g, k0)
    if bound is None:
        return
    found = first(product(g, m))
    assert found is not None, (k0, bound)
    assert found[0] <= bound, (k0, bound, found)
