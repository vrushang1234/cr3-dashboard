"""T5.22 / T5.24 tests: `check_speeds` (tools.md 11, ruling 109), black box, on synthetic
recordings.

Expected figures come from `tests/speedutil.reference`, a separate plain implementation of the
specification text, and from hand arithmetic in the small cases.
"""

from __future__ import annotations

import math
import random
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from backend.tools import check_speeds
from tests.speedutil import (
    HEADER,
    REQUIRED,
    REST_Q,
    JointFn,
    Report,
    check,
    constant,
    covered_ms,
    csv_text,
    has_window,
    make_rows,
    median_interval_ms,
    reference,
    run_tool,
    trapezoid,
    write_csv,
)

ROOT = Path(__file__).resolve().parents[3]
JOINTS = (1, 2, 3, 4, 5, 6)


def still_file(tmp_path: Path, count: int = 200, **kwargs: object) -> Path:
    return write_csv(tmp_path / "rec.csv", make_rows(count, **kwargs))  # type: ignore[arg-type]


def moving_file(
    tmp_path: Path, joints: dict[int, JointFn], count: int = 300, **kwargs: object
) -> Path:
    return write_csv(tmp_path / "rec.csv", make_rows(count, joints=joints, **kwargs))  # type: ignore[arg-type]


def rows_from(times_s: list[float], q1: list[float], v1: list[float]):  # type: ignore[no-untyped-def]
    """Rows of joint 1 only (the others rest)."""
    return [
        (t * 1000.0, 0.0, [REST_Q[0] + q1[i], *REST_Q[1:]], [v1[i], 0, 0, 0, 0, 0])
        for i, t in enumerate(times_s)
    ]


def measure_rows(rows):  # type: ignore[no-untyped-def]
    times = [r[0] / 1000.0 for r in rows]
    q = [[r[2][j] for r in rows] for j in range(6)]
    qd = [[r[3][j] for r in rows] for j in range(6)]
    return check_speeds.measure(times, q, qd)


# ---------------------------------------------------------------- 1. the measurement


def test_measure_agrees_with_the_reference_on_random_uneven_recordings() -> None:
    rng = random.Random(5220)
    for _ in range(12):
        gaps = [round(rng.uniform(2.0, 16.0), 3) for _ in range(180)]
        times = [1_700_000_000_000.0]
        for gap in gaps:
            times.append(round(times[-1] + gap, 3))
        # some backward jumps of the controller's clock
        for at in rng.sample(range(10, 170), 2):
            for k in range(at, len(times)):
                times[k] -= 400.0
        rate = [rng.uniform(-30, 30) for _ in range(6)]
        scale = [rng.uniform(0.5, 1.5) for _ in range(6)]
        joints = {
            j: (lambda t, r=rate[j - 1], s=scale[j - 1]: (r * t, r * s + rng.uniform(-2, 2)))
            for j in JOINTS
        }
        rows = make_rows(len(times), times_ms=times, joints=joints)
        want = reference(rows)
        got = measure_rows(rows)
        for j in range(6):
            assert got[j].reported_up_to_deg_s == pytest.approx(
                want[j].reported, rel=1e-4, abs=1e-4
            )
            assert got[j].measured_up_to_deg_s == pytest.approx(
                want[j].measured, rel=1e-4, abs=1e-4
            )
            assert got[j].largest_difference_deg_s == pytest.approx(
                want[j].diff, rel=1e-4, abs=1e-4
            )
            assert got[j].opposite_windows == want[j].opposite
            assert got[j].moved == want[j].moved
            if want[j].moved:
                assert got[j].shift_rows == want[j].shift, (j, want[j].costs)
                assert got[j].delay_ms == pytest.approx(
                    want[j].delay_ms, abs=0.01
                )  # 1.7e9 s stamps
            else:
                assert got[j].delay_ms is None
            if want[j].ratio is None:
                assert got[j].typical_ratio is None
            else:
                assert got[j].typical_ratio == pytest.approx(want[j].ratio, rel=1e-4, abs=1e-4)


def test_hand_worked_small_case_with_an_even_number_of_windows() -> None:
    # rows at 0, 100, 200, 300 ms: windows end at rows 2 (rows 0-2) and 3 (rows 1-3);
    # row 1 has a 0.1 s span and is skipped. Joint 1 angles 0, 1, 2, 4; speeds 10, 10, 10, 20.
    # window 1: rate 2/0.2 = 10, mean 10, ratio 1.0. window 2: rate 3/0.2 = 15, mean 40/3, ratio
    # 0.8889. Reported up to 13.333, measured up to 15, largest difference 10 - 10 = 0 and
    # |13.333 - 15| = 1.667.
    q1 = [0.0, 1.0, 2.0, 4.0]
    v1 = [10.0, 10.0, 10.0, 20.0]
    times = [0.0, 0.1, 0.2, 0.3]
    figures = check_speeds.measure(times, [q1] + [[0.0] * 4] * 5, [v1] + [[0.0] * 4] * 5)
    j1 = figures[0]
    assert j1.reported_up_to_deg_s == pytest.approx(40.0 / 3.0)
    assert j1.measured_up_to_deg_s == pytest.approx(15.0)
    assert j1.largest_difference_deg_s == pytest.approx(5.0 / 3.0)
    assert j1.opposite_windows == 0
    assert j1.moved is True
    # the shift search: only rows 2 and 3 have windows. Shift 0 costs (0 + 1.667) / 2, shift +1
    # (row 2 against row 3) 3.333 and shift -1 (row 3 against row 2) 5.0: shift 0, no delay
    assert j1.shift_rows == 0
    assert j1.delay_ms == pytest.approx(0.0)
    # "the median of the ratios", two of them: the conventional median is their mean (0.9444).
    # The specification does not say what an even count gives; record what the tool does.
    assert j1.typical_ratio is not None
    assert 8.0 / 9.0 - 1e-9 <= j1.typical_ratio <= 1.0 + 1e-9
    assert j1.typical_ratio == pytest.approx((1.0 + 8.0 / 9.0) / 2.0)
    for other in figures[1:]:
        assert other.moved is False
        assert other.typical_ratio is None
        assert other.reported_up_to_deg_s == 0.0
        assert other.delay_ms is None


def test_the_median_ratio_of_an_odd_count_is_the_middle_one() -> None:
    # rows every 100 ms, 0 to 400: windows end at rows 2, 3, 4 (three windows).
    q1 = [0.0, 1.0, 2.0, 4.0, 6.0]  # window rates 10, 15, 20
    v1 = [0.0, 0.0, 10.0, 10.0, 10.0]  # means 10/3, 20/3, 30/3 = 3.333, 6.667, 10
    rows = rows_from([0.0, 0.1, 0.2, 0.3, 0.4], q1, v1)
    j1 = measure_rows(rows)[0]
    want = reference(rows, (1,))[0]
    # the ratios are taken at the shift found (ruling 111): the median of the ratios of its pairs
    assert j1.shift_rows == want.shift
    assert want.ratio is not None
    assert j1.typical_ratio == pytest.approx(want.ratio)
    # at shift 0 the three ratios are 0.3333, 0.4444, 0.5: the middle one is 0.4444
    zero = [t / r for t, r in ((10 / 3, 10.0), (20 / 3, 15.0), (10.0, 20.0))]
    assert sorted(zero)[1] == pytest.approx(4.0 / 9.0)


def test_window_rule_rows_within_a_fifth_of_a_second() -> None:
    # 10 ms steps, joint 1 at 10 deg/s, reported 10: every window has span 0.2 s exactly or less
    rows = make_rows(100, step_ms=10.0, joints={1: constant(10.0)})
    figures = measure_rows(rows)
    assert figures[0].measured_up_to_deg_s == pytest.approx(10.0, rel=1e-9)
    assert figures[0].reported_up_to_deg_s == pytest.approx(10.0)
    assert figures[0].typical_ratio == pytest.approx(1.0)


def test_a_window_is_never_longer_than_a_fifth_of_a_second() -> None:
    # a 1 deg step in joint 1 between two rows 150 ms apart, then rows at 150 ms: windows of
    # two rows span 150 ms (< 0.19, skipped); the rule never joins three rows (300 ms)
    times = [0.0, 150.0, 300.0, 450.0]
    q1 = [0.0, 0.0, 6.0, 6.0]
    figures = check_speeds.measure(
        [t / 1000 for t in times], [q1] + [[0.0] * 4] * 5, [[0.0] * 4] * 6
    )
    assert figures[0].moved is False  # no qualifying window at all
    assert figures[0].measured_up_to_deg_s == 0.0


@pytest.mark.parametrize(("last_ms", "has_window"), [(189.0, False), (191.0, True), (200.0, True)])
def test_windows_under_0_19_s_are_skipped(last_ms: float, has_window: bool) -> None:
    q1 = [0.0, 10.0]
    figures = check_speeds.measure(
        [0.0, last_ms / 1000.0], [q1] + [[0.0] * 2] * 5, [[5.0, 5.0]] + [[0.0] * 2] * 5
    )
    assert figures[0].moved is has_window
    if has_window:
        assert figures[0].measured_up_to_deg_s == pytest.approx(10.0 / (last_ms / 1000.0))
        assert figures[0].reported_up_to_deg_s == pytest.approx(5.0)
    else:
        assert figures[0].measured_up_to_deg_s == 0.0
        assert figures[0].reported_up_to_deg_s == 0.0


def test_signed_window_means_let_opposite_speeds_cancel() -> None:
    # tools.md 11: "speed[i] is the mean of the reported speeds (signed)". Rows every 100 ms;
    # window of row i = rows i-2..i; joint 1 rises 10 deg/s throughout. Reported speeds
    # +10, -10, +10, -10, +10: window means 10/3, -10/3, 10/3. "reported up to" is the largest
    # |mean| = 3.333 (the mean of absolute values would be 10).
    q1 = [0.0, 1.0, 2.0, 3.0, 4.0]
    v1 = [10.0, -10.0, 10.0, -10.0, 10.0]
    rows = rows_from([0.0, 0.1, 0.2, 0.3, 0.4], q1, v1)
    j1 = measure_rows(rows)[0]
    assert j1.reported_up_to_deg_s == pytest.approx(10.0 / 3.0)
    want = reference(rows, (1,))[0]
    assert j1.shift_rows == want.shift
    assert j1.opposite_windows == want.opposite
    assert j1.typical_ratio == pytest.approx(want.ratio)


def test_figures_per_joint_use_signed_means_in_the_reference_and_the_tool() -> None:
    rng = random.Random(77)
    rows = make_rows(
        300,
        joints={
            1: lambda t: (3.0 * t, 3.0 + rng.uniform(-4, 4)),
            2: lambda t: (-2.0 * t, -2.0 + rng.uniform(-3, 3)),
        },
    )
    want = reference(rows, (1, 2))
    got = measure_rows(rows)
    for j in (0, 1):
        assert got[j].reported_up_to_deg_s == pytest.approx(want[j].reported, abs=1e-9)
        assert got[j].opposite_windows == want[j].opposite
        assert got[j].largest_difference_deg_s == pytest.approx(want[j].diff, abs=1e-9)


def test_a_clock_that_goes_backwards_restarts_the_windows(tmp_path: Path) -> None:
    # joint 1 is 50 deg further on after the jump: no window may span it. Two stretches of 0.7 s:
    # each is shorter than 1.0 s but the recording covers 1.386 s (the sum of the forward steps).
    first = [1_000_000.0 + 7 * k for k in range(100)]
    second = [100.0 + 7 * k for k in range(100)]
    times = first + second
    rows = make_rows(len(times), times_ms=times)
    rows = [
        (r[0], r[1], [REST_Q[0] + (50.0 if i >= 100 else 0.0), *list(r[2][1:])], r[3])
        for i, r in enumerate(rows)
    ]
    figures = measure_rows(rows)
    assert figures[0].measured_up_to_deg_s == 0.0
    assert figures[0].moved is False
    path = write_csv(tmp_path / "jump.csv", rows)
    report = check(["still", str(path)])
    assert report.result == "Result: PASS", report.text
    # a clock set back neither shortens the length nor makes it negative: 198 steps of 7 ms
    assert float(report.first[2]) == pytest.approx(1.386, abs=1e-3)
    assert covered_ms([r[0] for r in rows]) == pytest.approx(1386.0)
    # the same jump with a window-spanning pairing would have shown 50 deg in 0.2 s: the reference
    # (which restarts the windows) agrees with the tool that nothing moved
    assert reference(rows, (1,))[0].measured == 0.0
    assert check(["moving", str(path), "--joint", "1"]).verdicts[0] == "DID NOT MOVE"


def test_a_clock_that_goes_backwards_a_little_restarts_the_windows() -> None:
    # 400 ms of rows, then the clock steps back 100 ms and goes on; the angle changes at the step.
    first = [1000.0 + 7 * k for k in range(60)]
    second = [first[-1] - 100.0 + 7 * k for k in range(1, 60)]
    times = first + second
    rows = make_rows(len(times), times_ms=times)
    rows = [
        (r[0], r[1], [REST_Q[0] + (30.0 if i >= 60 else 0.0), *list(r[2][1:])], r[3])
        for i, r in enumerate(rows)
    ]
    assert measure_rows(rows)[0].measured_up_to_deg_s == 0.0
    want = reference(rows)
    assert want[0].measured == 0.0


def test_windows_restart_at_the_jump_and_still_count_the_rest() -> None:
    # joint 1 moves at 10 deg/s in both runs, the clock jumps back between them: both runs measure
    first = [5000.0 + 7 * k for k in range(100)]
    second = [100.0 + 7 * k for k in range(100)]
    times = first + second
    rows = make_rows(len(times), times_ms=times, joints={1: constant(10.0)})
    # make the angle continuous across the jump so only the restart rule can matter
    rows = [
        (r[0], r[1], [REST_Q[0] + 10.0 * (i * 0.007), *list(r[2][1:])], r[3])
        for i, r in enumerate(rows)
    ]
    figures = measure_rows(rows)
    want = reference(rows)
    assert figures[0].measured_up_to_deg_s == pytest.approx(10.0, rel=1e-6)
    assert figures[0].measured_up_to_deg_s == pytest.approx(want[0].measured, rel=1e-9)
    assert figures[0].typical_ratio == pytest.approx(1.0, rel=1e-6)


def test_uneven_controller_time_steps_use_the_stamps_not_the_row_count() -> None:
    # constant 10 deg/s, reported 10, but rows at wildly uneven times
    rng = random.Random(1)
    times = [1000.0]
    for _ in range(250):
        times.append(round(times[-1] + rng.choice([1.0, 3.0, 9.0, 21.0, 40.0]), 3))
    rows = make_rows(len(times), times_ms=times, joints={1: constant(10.0)})
    j1 = measure_rows(rows)[0]
    assert j1.moved
    assert j1.measured_up_to_deg_s == pytest.approx(10.0, rel=1e-9)
    assert j1.reported_up_to_deg_s == pytest.approx(10.0)
    assert j1.largest_difference_deg_s < 1e-9
    assert j1.typical_ratio == pytest.approx(1.0)


@pytest.mark.parametrize("kind", ["constant", "backwards", "bursty", "frozen"])
def test_the_host_time_does_not_change_the_figures(tmp_path: Path, kind: str) -> None:
    rng = random.Random(3)

    def host(i: int) -> float:
        if kind == "constant":
            return 12.5
        if kind == "backwards":
            return 100.0 - i * 0.5
        if kind == "bursty":
            return (i // 40) * 0.3  # packets of a burst share a host time
        return rng.uniform(0.0, 50.0)

    joints = {2: constant(-12.0, -11.9), 5: constant(3.0, 3.1)}
    good = make_rows(300, joints=joints)
    odd = make_rows(300, joints=joints, host_s=host)
    a = check(["moving", str(write_csv(tmp_path / "a.csv", good)), "--joint", "2"])
    b = check(["moving", str(write_csv(tmp_path / "b.csv", odd)), "--joint", "2"])
    assert a.text.splitlines()[1:] == b.text.splitlines()[1:]
    assert a.first[1] == b.first[1]  # same rows, same controller length


def test_the_first_line_gives_rows_and_both_clocks(tmp_path: Path) -> None:
    rows = make_rows(201, step_ms=10.0, host_s=lambda i: 3.0 + i * 0.011)
    report = check(["still", str(write_csv(tmp_path / "rec.csv", rows))])
    assert report.first[1] == "201"
    assert float(report.first[2]) == pytest.approx(2.0, abs=1e-3)
    assert float(report.first[3]) == pytest.approx(2.2, abs=1e-3)


def test_reported_measured_difference_and_ratio_on_a_simple_motion() -> None:
    # joint 3 at 8 deg/s, reported 7.5 throughout: reported up to 7.5, measured 8, diff 0.5,
    # ratio 0.9375
    j = measure_rows(make_rows(300, joints={3: constant(8.0, 7.5)}))[2]
    assert j.reported_up_to_deg_s == pytest.approx(7.5)
    assert j.measured_up_to_deg_s == pytest.approx(8.0, rel=1e-9)
    assert j.largest_difference_deg_s == pytest.approx(0.5, rel=1e-6)
    assert j.typical_ratio == pytest.approx(0.9375, rel=1e-6)
    assert j.opposite_windows == 0


def test_largest_difference_is_the_worst_window_not_the_mean() -> None:
    # 10 deg/s throughout, reported 10 except a short burst reported 12
    def fn(t: float) -> tuple[float, float]:
        return 10.0 * t, (12.0 if 1.0 <= t <= 1.6 else 10.0)

    j = measure_rows(make_rows(300, joints={1: fn}))[0]
    assert j.reported_up_to_deg_s == pytest.approx(12.0)
    assert j.largest_difference_deg_s == pytest.approx(2.0, abs=1e-6)
    assert j.typical_ratio == pytest.approx(1.0, abs=0.05)


def test_opposite_sign_windows_are_counted_only_above_the_floor() -> None:
    # joint 1 rises at 1 deg/s; the reported speed is -1 in the last 15 rows. The count is made at
    # the shift found and where |speed| >= 0.15: the tool and the reference agree on it.
    count = 120
    rows = make_rows(count, joints={1: constant(1.0)})
    rows = [
        (r[0], r[1], r[2], [-1.0 if i >= count - 15 else 1.0, *list(r[3][1:])])
        for i, r in enumerate(rows)
    ]
    assert measure_rows(rows)[0].opposite_windows == reference(rows)[0].opposite


def test_a_negated_reported_speed_is_opposite_in_every_moving_window() -> None:
    rows = make_rows(200, joints={4: constant(2.0, -2.0)})
    j = measure_rows(rows)[3]
    want = reference(rows, (4,))[3]
    assert want.shift == 0  # every shift costs 4: nearest zero
    assert j.shift_rows == 0
    assert want.opposite > 100
    assert j.opposite_windows == want.opposite
    assert j.typical_ratio == pytest.approx(1.0, rel=1e-6)  # the ratio uses absolute speeds


def test_opposite_sign_with_a_falling_angle() -> None:
    rows = make_rows(100, joints={4: constant(-2.0, 2.0)})  # falls, reported positive
    j = measure_rows(rows)[3]
    assert j.opposite_windows > 0
    assert j.typical_ratio == pytest.approx(1.0, rel=1e-6)


def test_noise_on_a_nearly_still_speed_is_not_opposite() -> None:
    # the angle rises at 1 deg/s but the reported speed is noise of +-0.1 deg/s (below the floor of
    # 0.15): whatever its sign, nothing counts as opposite
    rng = random.Random(3)
    rows = make_rows(200, joints={2: lambda t: (1.0 * t, rng.uniform(-0.1, 0.1))})
    j = measure_rows(rows)[1]
    assert j.opposite_windows == 0
    assert reference(rows, (2,))[1].opposite == 0


@pytest.mark.parametrize(
    ("delta_deg", "moved"), [(0.058, False), (0.0585, False), (0.0615, True), (0.062, True)]
)
def test_moved_boundary_just_below_and_above_0_3_deg_s(delta_deg: float, moved: bool) -> None:
    # rows at 0 and 200 ms: one window of 0.2 s, rate = delta / 0.2
    j = check_speeds.measure([0.0, 0.2], [[0.0, delta_deg]] + [[0.0] * 2] * 5, [[0.0] * 2] * 6)[0]
    assert j.moved is moved


def test_moved_at_exactly_0_3_deg_s() -> None:
    # 0.06 deg in 0.2 s is "at" the limit in decimal arithmetic; "rate >= 0.3" says moved.
    # (In binary floating point 0.06 / 0.2 can land an ulp below 0.3.)
    j = check_speeds.measure([0.0, 0.2], [[0.0, 0.06]] + [[0.0] * 2] * 5, [[0.0] * 2] * 6)[0]
    assert j.moved is True


# ---------------------------------------------------------------- 2. still


def test_a_perfectly_still_file_passes(tmp_path: Path) -> None:
    report = check(["still", str(still_file(tmp_path))])
    assert report.result == "Result: PASS"
    assert report.verdicts == ["ok"] * 6
    for joint in JOINTS:
        assert report.figures(joint) == (0.0, 0.0, 0.0, "n/a", None)  # n/a, not 0


def test_reported_speed_at_and_over_0_25_deg_s(tmp_path: Path) -> None:
    for value, passes in [(0.25, True), (0.2499, True), (0.2501, False), (-0.2501, False)]:
        for joint in JOINTS:
            rows = make_rows(200, joints={joint: lambda _t, v=value: (0.0, v)})
            path = write_csv(tmp_path / "r.csv", rows)
            report = check(["still", str(path)])
            want = ["ok"] * 6
            if not passes:
                want[joint - 1] = "NOT STILL"
            assert report.verdicts == want, (value, joint)
            assert report.result == ("Result: PASS" if passes else "Result: FAIL")


def test_measured_change_at_and_over_0_25_deg_s(tmp_path: Path) -> None:
    for rate, passes in [(0.2495, True), (0.2505, False), (-0.2505, False), (-0.2495, True)]:
        for joint in JOINTS:
            rows = make_rows(200, joints={joint: lambda t, r=rate: (r * t, 0.0)})
            report = check(["still", str(write_csv(tmp_path / "r.csv", rows))])
            want = ["ok"] * 6
            if not passes:
                want[joint - 1] = "NOT STILL"
            assert report.verdicts == want, (rate, joint)
            assert report.result == ("Result: PASS" if passes else "Result: FAIL")


def test_one_joint_failing_fails_the_result_and_names_it(tmp_path: Path) -> None:
    rows = make_rows(200, joints={4: constant(5.0)})
    report = check(["still", str(write_csv(tmp_path / "r.csv", rows))])
    assert report.result == "Result: FAIL"
    assert report.code == 1
    assert report.verdicts == ["ok", "ok", "ok", "NOT STILL", "ok", "ok"]
    assert report.lines[3][0].startswith("J4:")


def test_two_joints_failing_name_both(tmp_path: Path) -> None:
    rows = make_rows(200, joints={1: constant(5.0), 6: lambda _t: (0.0, 1.0)})
    report = check(["still", str(write_csv(tmp_path / "r.csv", rows))])
    assert report.verdicts == ["NOT STILL", "ok", "ok", "ok", "ok", "NOT STILL"]


def test_a_brief_spike_in_one_window_fails_still(tmp_path: Path) -> None:
    def fn(t: float) -> tuple[float, float]:
        return 0.0, (3.0 if 0.5 <= t <= 0.52 else 0.0)

    # a few rows of 3 deg/s in a window of 29 rows: the mean is 3 * 3 / 29 = 0.31 > 0.25
    rows = make_rows(200, joints={2: fn})
    report = check(["still", str(write_csv(tmp_path / "r.csv", rows))])
    assert report.verdicts[1] == "NOT STILL"


def test_still_mode_ignores_which_joint_and_a_moving_file_fails(tmp_path: Path) -> None:
    report = check(["still", str(moving_file(tmp_path, {3: constant(10.0)}))])
    assert report.result == "Result: FAIL"
    assert report.verdicts[2] == "NOT STILL"


def test_still_file_with_the_larger_recorder_row_count(tmp_path: Path) -> None:
    rows = make_rows(1500, step_ms=8.0)
    report = check(["still", str(write_csv(tmp_path / "r.csv", rows))])
    assert report.result == "Result: PASS"
    assert report.first[1] == "1500"


def test_the_tool_reads_columns_by_name_not_by_position(tmp_path: Path) -> None:
    rows = make_rows(200, joints={2: constant(5.0)})
    header = list(reversed(HEADER))
    text = csv_text(rows, header)
    path = tmp_path / "rev.csv"
    path.write_text(text, encoding="utf-8")
    report = check(["still", str(path)])
    assert report.verdicts[1] == "NOT STILL"
    # and a file with only the required columns
    only = tmp_path / "only.csv"
    only.write_text(csv_text(rows, REQUIRED), encoding="utf-8")
    assert check(["still", str(only)]).verdicts == check(["still", str(path)]).verdicts


# ---------------------------------------------------------------- 3. moving


def jog(top_deg_s: float, **kwargs: float) -> JointFn:
    """A trapezoid jog (0.3 s ramps, 3 s in all, from 0.5 s); `scale`, `delay_s` and a negative
    `top_deg_s` (the other direction) are the ways a test spoils the reported speed."""
    sign = -1.0 if top_deg_s < 0 else 1.0
    base = trapezoid(abs(top_deg_s), **kwargs)  # type: ignore[arg-type]
    return lambda t: (sign * base(t)[0], sign * base(t)[1])


def moving(
    tmp_path: Path, joint: int, joints: dict[int, JointFn], count: int = 600, step_ms: float = 7.0
) -> Report:
    rows = make_rows(count, step_ms=step_ms, joints=joints)
    path = write_csv(tmp_path / "m.csv", rows)
    return check(["moving", str(path), "--joint", str(joint)])


RATIO_RANGE = (0.8, 1.25)


def failed_conditions(report: Report, joint: int) -> set[str]:
    """Which of the four conditions of tools.md 11 the printed figures of `joint` break."""
    _reported, measured, diff, ratio, opposite = report.figures(joint)
    delay = report.delay_ms(joint)
    failed: set[str] = set()
    if ratio == "n/a" or not RATIO_RANGE[0] <= float(ratio) <= RATIO_RANGE[1]:
        failed.add("ratio")
    if opposite:
        failed.add("sign")
    if delay is None or abs(delay) > 200:
        failed.add("delay")
    if diff > 0.25 + 0.25 * measured:
        failed.add("difference")
    return failed


@pytest.mark.parametrize("joint", JOINTS)
@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_the_jogged_joint_passes_when_reported_matches_in_both_directions(
    tmp_path: Path, joint: int, sign: float
) -> None:
    report = moving(tmp_path, joint, {joint: jog(sign * 6.0)})
    assert report.result == "Result: PASS", report.text
    assert report.code == 0
    want = ["did not move"] * 6
    want[joint - 1] = "ok"
    assert report.verdicts == want
    reported, measured, diff, ratio, opposite = report.figures(joint)
    assert (reported, measured, ratio, opposite) == (6.0, 6.0, "1.00", 0)
    assert diff < 0.1
    assert report.delay_ms(joint) == 0
    for other in JOINTS:
        if other != joint:
            assert report.delay_ms(other) is None
            assert report.lines[other - 1][7] == "n/a"
            assert report.figures(other)[3:] == ("n/a", None)  # ratio and count: n/a


@pytest.mark.parametrize("joint", JOINTS)
def test_a_wrong_joint_number_fails_for_each_joint(tmp_path: Path, joint: int) -> None:
    other = joint % 6 + 1
    report = moving(tmp_path, joint, {other: jog(6.0)})
    assert report.result == "Result: FAIL"
    assert report.verdicts[joint - 1] == "DID NOT MOVE"
    assert report.verdicts[other - 1] == "MOVED"
    assert report.code == 1


@pytest.mark.parametrize("joint", JOINTS)
def test_a_still_file_fails_moving_for_each_joint(tmp_path: Path, joint: int) -> None:
    report = moving(tmp_path, joint, {})
    assert report.result == "Result: FAIL"
    assert report.verdicts[joint - 1] == "DID NOT MOVE"
    assert [v for n, v in enumerate(report.verdicts) if n != joint - 1] == ["did not move"] * 5
    assert report.lines[joint - 1][7] == "n/a"  # no delay for a joint that did not move
    assert report.figures(joint)[3:] == ("n/a", None)


def test_another_joint_moving_as_well_fails_even_if_the_target_is_fine(tmp_path: Path) -> None:
    report = moving(tmp_path, 2, {2: jog(6.0), 5: constant(2.0)})
    assert report.verdicts[1] == "ok"
    assert report.verdicts[4] == "MOVED"
    assert report.result == "Result: FAIL"


def test_a_very_slow_creep_of_another_joint_is_not_movement(tmp_path: Path) -> None:
    report = moving(tmp_path, 2, {2: jog(6.0), 5: constant(0.2, 0.2)})
    assert report.verdicts[4] == "did not move"
    assert report.result == "Result: PASS"


def test_the_median_ratio_hides_a_short_bad_stretch_but_the_difference_does_not(
    tmp_path: Path,
) -> None:
    base = jog(10.0)

    def fn(t: float) -> tuple[float, float]:
        angle, speed = base(t)
        return angle, (5.0 if 1.5 <= t <= 1.9 else speed)

    report = moving(tmp_path, 1, {1: fn})
    assert report.figures(1)[3] == "1.00"
    assert failed_conditions(report, 1) == {"difference"}
    assert report.verdicts[0] == "DIFFERENT"


# ---- the four conditions, each broken alone and each just inside its limit


@pytest.mark.parametrize(
    ("top", "scale", "ok"),
    [
        (1.0, 0.805, True),  # just inside 0.8
        (1.0, 0.795, False),  # just under it; the difference 0.205 is inside 0.35
        (0.9, 1.245, True),  # just inside 1.25
        (0.9, 1.255, False),  # just over it; the difference 0.23 is inside 0.34
        (5.0, 0.795, False),
        (5.0, 1.255, False),
    ],
)
def test_the_ratio_limits_with_no_delay(tmp_path: Path, top: float, scale: float, ok: bool) -> None:
    rows = make_rows(600, joints={3: jog(top, scale=scale)})
    report = check(["moving", str(write_csv(tmp_path / "r.csv", rows)), "--joint", "3"])
    exact_ratio = reference(rows, (3,))[2].ratio  # the printed ratio has two decimals only
    assert exact_ratio is not None
    assert exact_ratio == pytest.approx(scale, abs=1e-6)
    # a scale error alone shifts the best match a few rows; the delay stays far inside 200 ms
    assert abs(report.delay_ms(3) or 0) <= 50
    assert report.figures(3)[4] == 0
    got = failed_conditions(report, 3)
    if ok:
        assert got == set(), report.text
        assert 0.8 <= exact_ratio <= 1.25
        assert report.verdicts[2] == "ok"
        assert report.result == "Result: PASS"
    else:
        assert not 0.8 <= exact_ratio <= 1.25
        if top <= 1.0:  # the other three are satisfied: the difference is 0.2 against 0.34
            assert got <= {"ratio"}, report.text
        assert report.verdicts[2] == "DIFFERENT"
        assert report.result == "Result: FAIL"


def start_jog(top: float, neg: float, until_s: float) -> JointFn:
    """A jog whose reported speed is `neg` from the start of the motion (0.5 s) until `until_s`."""
    base = jog(top)

    def fn(t: float) -> tuple[float, float]:
        angle, speed = base(t)
        return angle, (neg if 0.5 <= t < until_s else speed)

    return fn


def test_the_sign_condition_alone_a_real_opposite_stretch(tmp_path: Path) -> None:
    # 10 deg/s jog; for its first 0.08 s the reported speed is -1 deg/s (above the 0.15 floor), so
    # that the first windows, which are moving ones, have a clearly negative mean. The ratio, the
    # delay and the difference (0.9 against 2.75) are inside their limits.
    rows = make_rows(600, joints={1: start_jog(10.0, -1.0, 0.58)})
    report = check(["moving", str(write_csv(tmp_path / "o.csv", rows)), "--joint", "1"])
    want = reference(rows, (1,))[0]
    assert want.opposite >= 1
    assert report.figures(1)[4] == want.opposite
    assert failed_conditions(report, 1) == {"sign"}, report.text
    assert report.verdicts[0] == "DIFFERENT"
    assert report.result == "Result: FAIL"


def test_noise_below_the_floor_at_the_start_of_a_jog_is_not_a_sign_error(tmp_path: Path) -> None:
    # the same jog with the reported speed -0.05 (under the floor of 0.15) for 0.1 s: the 73 wrong
    # FAILs of the first scan. Not opposite; the jog passes.
    rows = make_rows(600, joints={1: start_jog(10.0, -0.05, 0.6)})
    report = check(["moving", str(write_csv(tmp_path / "o.csv", rows)), "--joint", "1"])
    assert report.figures(1)[4] == 0
    assert report.result == "Result: PASS", report.text


def test_the_same_jog_without_the_opposite_window_passes(tmp_path: Path) -> None:
    report = moving(tmp_path, 1, {1: jog(10.0)})
    assert report.figures(1)[4] == 0
    assert report.result == "Result: PASS"


@pytest.mark.parametrize("top", [0.9, 5.0, 18.0])
@pytest.mark.parametrize(
    ("delay_ms", "ok"),
    [(192, True), (200, True), (208, False), (216, False)],
)
def test_the_delay_condition_alone_with_a_perfect_scale(
    tmp_path: Path, top: float, delay_ms: int, ok: bool
) -> None:
    # 8 ms rows: 200 ms is 25 rows exactly. The specification says "at most 200 ms", so exactly
    # 200 passes (ruling 109) and the next row (208 ms) does not. The tool reports the shift times
    # the median interval, so 25 rows is 200.0 ms.
    report = moving(tmp_path, 4, {4: jog(top, delay_s=delay_ms / 1000.0)}, 1000, 8.0)
    assert report.delay_ms(4) == delay_ms
    got = failed_conditions(report, 4)
    assert got == (set() if ok else {"delay"}), report.text
    assert report.verdicts[3] == ("ok" if ok else "DIFFERENT")


@pytest.mark.parametrize(("delay_ms", "ok"), [(196, True), (203, False)])
def test_the_delay_limit_with_7_ms_rows_uses_the_shift_times_the_interval(
    tmp_path: Path, delay_ms: int, ok: bool
) -> None:
    # 28 rows of 7 ms are 196 ms (inside), 29 rows are 203 ms (outside)
    report = moving(tmp_path, 4, {4: jog(5.0, delay_s=delay_ms / 1000.0)}, 800, 7.0)
    assert report.delay_ms(4) == delay_ms
    assert report.verdicts[3] == ("ok" if ok else "DIFFERENT")


def burst_jog(top: float, extra: float) -> JointFn:
    """A jog whose reported speed is `extra` too high from 1.2 s to 2.2 s, inside the cruise."""
    base = jog(top)

    def fn(t: float) -> tuple[float, float]:
        angle, speed = base(t)
        return angle, speed + (extra if 1.2 <= t < 2.2 else 0.0)

    return fn


@pytest.mark.parametrize("top", [0.9, 5.0, 10.0, 18.0])
@pytest.mark.parametrize("margin", [-0.01, 0.01])
def test_the_difference_limit_is_0_25_plus_a_quarter_of_the_measured_speed(
    tmp_path: Path, top: float, margin: float
) -> None:
    limit = 0.25 + 0.25 * top
    # a whole window inside the burst has mean top + extra: its difference is `extra`; the ratio
    # (at most 1.4 in the burst, median 1.00), the sign and the delay are fine
    report = moving(tmp_path, 6, {6: burst_jog(top, limit + margin)})
    got = failed_conditions(report, 6)
    assert abs(report.delay_ms(6) or 0) <= 50
    assert report.figures(6)[3] == "1.00"
    assert report.figures(6)[2] == pytest.approx(limit + margin, abs=0.002)
    if margin < 0:
        assert got == set(), report.text
        assert report.verdicts[5] == "ok"
        assert report.result == "Result: PASS"
    else:
        assert got == {"difference"}, report.text
        assert report.verdicts[5] == "DIFFERENT"
        assert report.result == "Result: FAIL"


# ---- things that must fail although a shift is searched


def noise_jog(top: float, seed: int) -> JointFn:
    rng = random.Random(seed)
    base = jog(top)
    return lambda t: (base(t)[0], rng.uniform(-top, top))


def offset_jog() -> JointFn:
    base = jog(0.9)
    return lambda t: (base(t)[0], base(t)[1] + 1.0)


@pytest.mark.parametrize(
    ("name", "make", "must_fail"),
    [
        ("halved", lambda: jog(5.0, scale=0.5), {"ratio", "difference"}),
        ("doubled", lambda: jog(5.0, scale=2.0), {"ratio", "difference"}),
        ("negated", lambda: jog(5.0, scale=-1.0), {"sign"}),
        ("offset 1 deg/s on a 0.9 deg/s jog", offset_jog, {"ratio", "difference"}),
        ("zero throughout", lambda: jog(5.0, scale=0.0), {"ratio", "difference"}),
        ("pure noise", lambda: noise_jog(5.0, 11), {"ratio"}),
    ],
)
def test_a_wrong_reported_speed_fails_whatever_the_shift(
    tmp_path: Path, name: str, make: Callable[[], JointFn], must_fail: set[str]
) -> None:
    report = moving(tmp_path, 2, {2: make()}, 800, 8.0)
    got = failed_conditions(report, 2)
    assert must_fail <= got, (name, got, report.text)
    assert report.verdicts[1] == "DIFFERENT"
    assert report.result == "Result: FAIL"


def test_the_reported_speed_of_another_joints_motion_fails(tmp_path: Path) -> None:
    # joint 2 jogs 0.5 s to 3.5 s; it reports what joint 3 did: a jog of the same size that ran
    # 3 s later (beyond the search), while joint 3 itself reports its own speed correctly
    own = jog(5.0)
    other = jog(5.0, start_s=3.5)
    rows = make_rows(
        1000,
        step_ms=8.0,
        joints={
            2: lambda t: (own(t)[0], other(t)[1]),
            3: lambda t: (other(t)[0], other(t)[1]),
        },
    )
    path = write_csv(tmp_path / "x.csv", rows)
    report = check(["moving", str(path), "--joint", "2"])
    assert report.verdicts[1] == "DIFFERENT"
    assert report.verdicts[2] == "MOVED"
    assert "difference" in failed_conditions(report, 2), report.text
    assert report.result == "Result: FAIL"


# ---- the delay


@pytest.mark.parametrize("top", [0.9, 5.0, 18.0])
@pytest.mark.parametrize("delay_ms", [0, 16, 40, 100, 200, -16, -40, -100, -200])
def test_a_filtered_speed_is_measured_and_passes(tmp_path: Path, top: float, delay_ms: int) -> None:
    report = moving(tmp_path, 5, {5: jog(top, delay_s=delay_ms / 1000.0)}, 1000, 8.0)
    got = report.delay_ms(5)
    assert got is not None
    assert abs(got - delay_ms) <= 8, report.text  # within one row of the truth
    word = report.lines[4][7]
    if delay_ms > 0:
        assert word.startswith("trails by "), word
    elif delay_ms < 0:
        assert word.startswith("leads by "), word
    else:
        assert word.endswith(" by 0 ms"), word
    assert report.verdicts[4] == "ok", report.text
    assert report.result == "Result: PASS", report.text


@pytest.mark.parametrize("top", [0.9, 5.0, 18.0])
@pytest.mark.parametrize("delay_ms", [208, 224, 250, 300, 390, -208, -224, -250, -300, -390])
def test_a_delay_beyond_200_ms_is_found_up_to_390_ms_either_way_and_fails(
    tmp_path: Path, top: float, delay_ms: int
) -> None:
    report = moving(tmp_path, 5, {5: jog(top, delay_s=delay_ms / 1000.0)}, 1000, 8.0)
    got = report.delay_ms(5)
    assert got is not None, report.text
    assert abs(got - delay_ms) <= 8, report.text
    assert "delay" in failed_conditions(report, 5)
    assert report.verdicts[4] == "DIFFERENT", report.text
    assert report.result == "Result: FAIL"


@pytest.mark.parametrize("top", [0.9, 5.0, 18.0])
@pytest.mark.parametrize("delay_ms", [400, 450, 600, -400, -450, -600])
def test_a_delay_of_400_ms_or_more_either_way_is_not_found_and_fails(
    tmp_path: Path, top: float, delay_ms: int
) -> None:
    report = moving(tmp_path, 5, {5: jog(top, delay_s=delay_ms / 1000.0)}, 1000, 8.0)
    assert report.lines[4][7] == "delay not found", report.text
    assert report.delay_ms(5) is None
    assert report.verdicts[4] == "DIFFERENT"
    assert report.result == "Result: FAIL"


@pytest.mark.parametrize("delay_ms", [200, -200])
def test_a_delay_of_exactly_200_ms_passes_the_specification_says_at_most(
    tmp_path: Path, delay_ms: int
) -> None:
    report = moving(tmp_path, 5, {5: jog(5.0, delay_s=delay_ms / 1000.0)}, 1000, 8.0)
    assert report.delay_ms(5) == delay_ms
    assert report.verdicts[4] == "ok"


def test_the_delay_is_the_shift_times_the_median_interval_with_uneven_rows(
    tmp_path: Path,
) -> None:
    # rows 5.3 ms apart, three gaps in ten 29.9 ms: median 5.3 ms, mean about 12.9 ms. (Not
    # multiples of 5 ms: a span of exactly 200.0 ms is at the edge of the window rule, where the
    # tool's arithmetic on seconds can differ from the exact one by one row.)
    rng = random.Random(24)
    times = [1_000_000.0]
    for _ in range(1100):
        times.append(times[-1] + (29.9 if rng.random() < 0.3 else 5.3))
    rows = make_rows(len(times), times_ms=times, joints={1: jog(5.0, delay_s=0.1)})
    want = reference(rows, (1,))[0]
    interval = median_interval_ms([r[0] for r in rows])
    mean_interval = (times[-1] - times[0]) / (len(times) - 1)
    assert interval == pytest.approx(5.3)
    assert want.shift is not None
    assert abs(want.shift) >= 5
    assert abs(want.shift * interval - want.shift * mean_interval) > 40  # the test has power
    report = check(["moving", str(write_csv(tmp_path / "u.csv", rows)), "--joint", "1"])
    assert abs(report.delay_ms(1) - want.shift * interval) <= 1.0  # whole ms
    assert report.verdicts[0] == "ok"


# ---- the shift search


def small_rows(
    rate_rows: list[int], speed_rows: list[int]
) -> list[tuple[float, float, list[float], list[float]]]:
    """Rows 0.1953125 s apart (exact in binary: a window is a row and the one before it, 0.195 s).
    Joint 1 steps by `rate_rows[i]` * 0.1953125 deg into row i (a window rate of that many deg/s);
    its reported speed in row i is `speed_rows[i]`."""
    h = 0.1953125
    q = 0.0
    rows = []
    for i, (r, v) in enumerate(zip(rate_rows, speed_rows, strict=True)):
        q += h * r
        rows.append(
            (i * h * 1000.0, 0.0, [REST_Q[0] + q, 20, 30, 40, 50, 60], [float(v), 0, 0, 0, 0, 0])
        )
    return rows


@pytest.mark.parametrize(
    ("rate_rows", "speed_rows", "tied", "chosen"),
    [
        # costs tie at -1 and +2 rows: the shift nearest zero, -1 (the reported speed leads)
        ([0, 0, 0, 0, 0, 2, 0, 0], [2, 0, 2, 4, 0, 2, 0, 4], (-1, 2), -1),
        # (the rows are 195 ms apart: the search covers 2 rows either way, ruling 115(c))
        # costs tie at -2 and -1 rows: -1
        ([0, 0, 0, 0, 2, 0, 0, 2, 2], [4, 2, 0, 0, 0, 2, 0, 4, 4], (-2, -1), -1),
        # every shift costs the same (the reported speed is zero, the arm moves at 4 deg/s): 0
        ([0] + [4] * 9, [0] * 10, (-2, 2), 0),
        # costs tie at -1 and +1 rows: equally near zero, the positive one
        ([0, 0, 0, 0, 0, 0, 2, 0], [2, 2, 0, 4, 2, 2, 0, 4], (-1, 1), 1),
    ],
)
def test_equal_costs_take_the_shift_nearest_zero(
    tmp_path: Path, rate_rows: list[int], speed_rows: list[int], tied: tuple[int, int], chosen: int
) -> None:
    rows = small_rows(rate_rows, speed_rows)
    want = reference(rows, (1,))[0]
    assert want.costs is not None
    assert abs(want.costs[tied[0]] - want.costs[tied[1]]) <= 1e-6  # a real tie
    assert want.costs[tied[0]] <= min(want.costs.values()) + 1e-6
    assert want.shift == chosen
    j1 = measure_rows(rows)[0]
    assert j1.shift_rows == chosen
    report = check(["moving", str(write_csv(tmp_path / "tie.csv", rows)), "--joint", "1"])
    assert report.delay_ms(1) == round(chosen * 195.3125)


# ---- which rows the cost uses


@pytest.mark.parametrize("pad_s", [0.0, 2.0, 6.0])
def test_a_long_still_part_does_not_drag_the_shift(tmp_path: Path, pad_s: float) -> None:
    # the jog's reported speed trails by 100 ms; before it the controller reports a constant
    # 2 deg/s "ghost" for the whole still time (neither window of such a row is a moving window),
    # and after it the arm rests for as long
    base = jog(0.9, delay_s=0.1, start_s=pad_s + 0.5)

    def fn(t: float) -> tuple[float, float]:
        angle, speed = base(t)
        return angle, (2.0 if t < pad_s + 0.4 else speed)

    count = int((pad_s + 3.5 + pad_s + 1.0) / 0.008)
    rows = make_rows(count, step_ms=8.0, joints={1: fn})
    want = reference(rows, (1,))[0]
    report = check(["moving", str(write_csv(tmp_path / "p.csv", rows)), "--joint", "1"])
    assert want.delay_ms is not None
    assert abs(want.delay_ms - 100.0) <= 8
    assert report.delay_ms(1) == want.delay_ms
    assert report.verdicts[0] == "ok", report.text


def test_a_shift_whose_pairs_have_no_moving_first_window_does_not_crash_the_tool(
    tmp_path: Path,
) -> None:
    """Every pair of the chosen shift has only the later window moving (the arm's one moving
    window is the last): "typical ratio" has no value. The tool must still answer in its own
    words, not stop with "unexpected error" (tools.md 1: no traceback)."""
    rows = small_rows([0, 0, 0, 0, 0, 0, 0, 0, 0, 2], [0, 0, 0, 2, 2, 0, 2, 2, 0, 0])
    code, text, err = run_tool(["moving", str(write_csv(tmp_path / "e.csv", rows)), "--joint", "1"])
    assert "unexpected error" not in text, text
    assert code in (0, 1), (code, text)
    assert "Traceback" not in text + err


def test_the_cost_counts_only_rows_where_a_window_is_moving() -> None:
    # a long still ghost before the jog: counting every row would take another shift
    base = jog(0.9, delay_s=0.1, start_s=4.0)

    def fn(t: float) -> tuple[float, float]:
        angle, speed = base(t)
        return angle, (2.0 if t < 3.5 else speed)

    rows = make_rows(900, step_ms=8.0, joints={1: fn})
    rule = reference(rows, (1,))[0]
    everything = reference(rows, (1,), all_rows_in_cost=True)[0]
    assert rule.shift != everything.shift  # the case discriminates
    assert measure_rows(rows)[0].shift_rows == rule.shift


def test_no_pairing_across_a_jump_of_the_controllers_clock() -> None:
    # stretch one: a slowly oscillating motion whose reported speed is 5 deg/s too high and 40 ms
    # late. stretch two (the clock jumps back): the arm rests, the reported speed is what stretch
    # one's speed was at its end. If the end of stretch one were paired with the start of stretch
    # two the best shift would be an ordinary one instead of the edge of the search.
    w = 2 * math.pi / 8.0

    def one(t: float) -> tuple[float, float]:
        return 8 * t + (3 / w) * (1 - math.cos(w * t)), 8 + 3 * math.sin(w * (t - 0.04)) + 5.0

    end = 8 + 3 * math.sin(w * 299 * 0.007)
    rows = make_rows(300, step_ms=7.0, joints={1: one}) + make_rows(
        300, step_ms=7.0, start_ms=100.0, joints={1: lambda _t: (0.0, end)}
    )
    rule = reference(rows, (1,))[0]
    across = reference(rows, (1,), pair_across_jumps=True)[0]
    assert (rule.shift, rule.found) == (-57, False)  # K = 57 rows of 7 ms in 0.4 s
    assert across.found  # the case discriminates
    j1 = measure_rows(rows)[0]
    assert j1.shift_rows == rule.shift
    assert j1.delay_found is False
    assert j1.largest_difference_deg_s == pytest.approx(rule.diff, abs=1e-9)


def test_a_perfectly_constant_speed_has_delay_zero_and_passes(tmp_path: Path) -> None:
    # no start and no end in the recording: no shift is better than another (all costs are within
    # float noise of 0), so the shift nearest zero is taken (ruling 111 d)
    for rate in (6.0, -6.0, 1.0):
        rows = make_rows(300, joints={3: constant(rate)})
        report = check(["moving", str(write_csv(tmp_path / "c.csv", rows)), "--joint", "3"])
        assert report.delay_ms(3) == 0, report.text
        assert report.verdicts[2] == "ok", report.text
        assert report.result == "Result: PASS"


@pytest.mark.parametrize("start_ms", [0.0, 1_000_000.0, 1_234_567.0, 1.7e12])
def test_the_stamps_do_not_change_the_figures_whatever_they_start_at(
    start_ms: float,
) -> None:
    # 8 ms rows: 200 ms is exactly 25 rows, on the edge of the window rule at every row. Rounding
    # to the microsecond makes the figures the same for any start (ruling 111 e).
    rows = make_rows(1000, step_ms=8.0, start_ms=start_ms, joints={1: jog(5.0, delay_s=0.1)})
    zero = make_rows(1000, step_ms=8.0, start_ms=0.0, joints={1: jog(5.0, delay_s=0.1)})
    got = measure_rows(rows)[0]
    base = measure_rows(zero)[0]
    want = reference(rows, (1,))[0]
    assert got.shift_rows == want.shift == base.shift_rows
    assert got.largest_difference_deg_s == pytest.approx(base.largest_difference_deg_s, abs=1e-6)
    assert got.reported_up_to_deg_s == pytest.approx(base.reported_up_to_deg_s, abs=1e-6)
    assert got.measured_up_to_deg_s == pytest.approx(base.measured_up_to_deg_s, abs=1e-6)
    assert got.typical_ratio == pytest.approx(base.typical_ratio, abs=1e-6)
    assert got.largest_difference_deg_s == pytest.approx(want.diff, abs=1e-6)
    assert got.measured_up_to_deg_s == pytest.approx(want.measured, abs=1e-6)


# ---- the cost of the search


@pytest.mark.serial  # a: the tool measures a 60 s recording in under 5 s
def test_a_60_second_recording_is_measured_in_under_5_seconds(tmp_path: Path) -> None:
    rng = random.Random(60)

    # 7500 rows at 8 ms; all six joints jog (the worst case for the shift search), with noise
    def joint_fn(j: int) -> JointFn:
        base = jog(3.0 + j, delay_s=0.05, start_s=5.0 * j)
        return lambda t: (base(t)[0], base(t)[1] + rng.uniform(-0.05, 0.05))

    rows = make_rows(7500, step_ms=8.0, joints={j: joint_fn(j) for j in JOINTS})
    path = write_csv(tmp_path / "long.csv", rows)
    started = time.perf_counter()
    code, text, _ = run_tool(["moving", str(path), "--joint", "1"])
    elapsed_s = time.perf_counter() - started
    assert code in (0, 1)
    assert text.splitlines()[-1] in ("Result: PASS", "Result: FAIL")
    assert elapsed_s < 5.0, f"{elapsed_s:.2f} s for 7500 rows"
    still_started = time.perf_counter()
    run_tool(["still", str(path)])
    assert time.perf_counter() - still_started < 5.0


# ---- a search for a wrong PASS and a wrong FAIL

PROFILE = st.tuples(
    st.floats(0.5, 20.0),  # top speed, deg/s
    st.floats(0.15, 0.6),  # ramp, s
    st.floats(1.0, 2.5),  # cruise, s
    st.sampled_from([1.0, -1.0]),
)


def run_profile(
    top: float,
    ramp: float,
    cruise: float,
    sign: float,
    delay_s: float,
    scale: float,
    noise: float,
    seed: int,
) -> Report:
    """A jog of that profile whose reported speed is `scale` times the true one, `delay_s` late,
    plus noise; the tool's report on joint 4."""
    total = 2 * ramp + cruise
    base = trapezoid(top, ramp, total, start_s=0.5)
    late = trapezoid(top, ramp, total, start_s=0.5, delay_s=delay_s)
    rng = random.Random(seed)
    joints = {
        4: lambda t: (
            sign * base(t)[0],
            sign * (scale * late(t)[1] + rng.uniform(-noise, noise)),
        ),
    }
    rows = make_rows(int((0.5 + total + 1.0) / 0.008), step_ms=8.0, joints=joints)
    with tempfile.TemporaryDirectory() as directory:
        path = write_csv(Path(directory) / "p.csv", rows)
        return check(["moving", str(path), "--joint", "4"])


def describe(top: float, ramp: float, cruise: float, sign: float, report: Report) -> str:
    return (
        f"top {top:.3f} ramp {ramp:.3f} cruise {cruise:.3f} sign {sign}: {report.lines[3][0]} "
        f"{sorted(failed_conditions(report, 4))}"
    )


def bad_case(kind: str, amount: float) -> tuple[float, float]:
    """(scale, delay in s) of a kind of bad reported speed; `amount` is from 0 to 1."""
    if kind == "too small":
        return 0.3 + 0.4 * amount, 0.0  # 0.3 to 0.7
    if kind == "too large":
        return 1.4 + 1.6 * amount, 0.0  # 1.4 to 3.0
    if kind == "negated":
        return -(0.9 + 0.2 * amount), 0.0
    if kind == "trails":
        return 1.0, 0.25 + 0.35 * amount  # 250 to 600 ms late
    return 1.0, -(0.25 + 0.35 * amount)  # 250 to 600 ms early


@given(
    profile=PROFILE,
    kind=st.sampled_from(["too small", "too large", "negated", "trails", "leads"]),
    amount=st.floats(0.0, 1.0),
    seed=st.integers(0, 10_000),
)
def test_a_bad_reported_speed_is_never_a_pass(
    profile: tuple[float, float, float, float], kind: str, amount: float, seed: int
) -> None:
    top, ramp, cruise, sign = profile
    scale, delay_s = bad_case(kind, amount)
    report = run_profile(top, ramp, cruise, sign, delay_s, scale, 0.0, seed)
    assert report.result != "Result: PASS", (
        f"WRONG PASS ({kind} {amount:.3f}, scale {scale:.3f}, delay {delay_s:.3f} s): "
        + describe(top, ramp, cruise, sign, report)
    )


@given(
    profile=PROFILE,
    scale=st.floats(0.9, 1.1),
    delay_s=st.floats(-0.15, 0.15),
    noise=st.floats(0.0, 0.02),
    seed=st.integers(0, 10_000),
)
def test_a_good_reported_speed_is_never_a_fail(
    profile: tuple[float, float, float, float],
    scale: float,
    delay_s: float,
    noise: float,
    seed: int,
) -> None:
    top, ramp, cruise, sign = profile
    report = run_profile(top, ramp, cruise, sign, delay_s, scale, noise, seed)
    assert report.result == "Result: PASS", (
        f"WRONG FAIL (scale {scale:.4f}, delay {delay_s:.4f} s, noise {noise:.4f}): "
        + describe(top, ramp, cruise, sign, report)
    )


# The widened families: as far toward the limits as the four conditions imply. The ratio allows
# 0.8 to 1.25 and the delay 200 ms; the margins here are scale 0.82 to 1.22 with a delay within
# 190 ms for GOOD, and scale under 0.78 or over 1.28, or a delay over 215 ms, for BAD.


@given(
    profile=PROFILE,
    scale=st.floats(0.82, 1.22),
    delay_s=st.floats(-0.19, 0.19),
    noise=st.floats(0.0, 0.02),
    seed=st.integers(0, 10_000),
)
def test_a_widened_good_reported_speed_is_never_a_fail(
    profile: tuple[float, float, float, float],
    scale: float,
    delay_s: float,
    noise: float,
    seed: int,
) -> None:
    top, ramp, cruise, sign = profile
    report = run_profile(top, ramp, cruise, sign, delay_s, scale, noise, seed)
    assert report.result == "Result: PASS", (
        f"WRONG FAIL (scale {scale:.4f}, delay {delay_s:.4f} s, noise {noise:.4f}): "
        + describe(top, ramp, cruise, sign, report)
    )


@given(
    profile=PROFILE,
    kind=st.sampled_from(["small", "large", "trails", "leads"]),
    amount=st.floats(0.0, 1.0),
    seed=st.integers(0, 10_000),
)
def test_a_widened_bad_reported_speed_is_never_a_pass(
    profile: tuple[float, float, float, float], kind: str, amount: float, seed: int
) -> None:
    top, ramp, cruise, sign = profile
    scale, delay_s = 1.0, 0.0
    if kind == "small":
        scale = 0.3 + 0.48 * amount  # up to 0.78
    elif kind == "large":
        scale = 1.28 + 1.7 * amount
    elif kind == "trails":
        delay_s = 0.215 + 0.385 * amount
    else:
        delay_s = -(0.215 + 0.385 * amount)
    report = run_profile(top, ramp, cruise, sign, delay_s, scale, 0.0, seed)
    assert report.result != "Result: PASS", (
        f"WRONG PASS ({kind} {amount:.3f}, scale {scale:.3f}, delay {delay_s:.3f} s): "
        + describe(top, ramp, cruise, sign, report)
    )


@pytest.mark.parametrize("scale", [0.9, 1.1])
@pytest.mark.parametrize("delay_s", [-0.15, 0.15])
def test_the_corners_of_the_good_family_pass(scale: float, delay_s: float) -> None:
    # includes the corner that failed the 10 % difference limit: scale 0.9, 150 ms, 20 deg/s,
    # a 0.15 s ramp
    for top, ramp in ((0.5, 0.15), (20.0, 0.15), (20.0, 0.6), (5.0, 0.3)):
        report = run_profile(top, ramp, 1.0, 1.0, delay_s, scale, 0.02, 1)
        assert report.result == "Result: PASS", (top, ramp, report.lines[3][0])


def test_the_25_percent_allowance_just_inside_and_just_outside_with_the_rest_satisfied(
    tmp_path: Path,
) -> None:
    # a burst of reported speed that is too high by 25 % of the measured speed plus 0.25
    for top in (0.9, 10.0):
        limit = 0.25 + 0.25 * top
        inside = moving(tmp_path, 1, {1: burst_jog(top, limit - 0.01)})
        outside = moving(tmp_path, 1, {1: burst_jog(top, limit + 0.01)})
        assert failed_conditions(inside, 1) == set()
        assert failed_conditions(outside, 1) == {"difference"}
        assert inside.result == "Result: PASS"
        assert outside.result == "Result: FAIL"


# ---------------------------------------------------------------- 4. refusals


def one_line(text: str) -> str:
    lines = text.splitlines()
    assert len(lines) == 1, text
    assert "Traceback" not in text
    assert text.isascii()
    assert lines[0].strip()
    return lines[0]


def refused(argv: list[str]) -> str:
    code, text, err = run_tool(argv)
    assert code == 1, (code, text, err)
    assert err == ""
    return one_line(text)


@pytest.mark.parametrize("mode", [["still"], ["moving", "--joint", "1"]])
def test_a_missing_file_is_refused(tmp_path: Path, mode: list[str]) -> None:
    message = refused([mode[0], str(tmp_path / "nothing.csv"), *mode[1:]])
    assert "nothing.csv" in message


def test_a_directory_is_refused(tmp_path: Path) -> None:
    refused(["still", str(tmp_path)])


def test_a_non_ascii_file_name_keeps_the_output_ascii(tmp_path: Path) -> None:
    message = refused(["still", str(tmp_path / "é中.csv")])
    assert message.isascii()


@pytest.mark.parametrize(
    "content",
    [b"\xff\xfe\x00\x01binary\x80\x81", b"just some words\nand more words\n", b"{}", b"\x00" * 50],
)
def test_a_file_that_is_not_a_csv_is_refused(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "x.csv"
    path.write_bytes(content)
    refused(["still", str(path)])


@pytest.mark.parametrize("column", REQUIRED)
def test_each_missing_column_is_refused_and_named(tmp_path: Path, column: str) -> None:
    header = [name for name in HEADER if name != column]
    rows = make_rows(200)
    path = tmp_path / "c.csv"
    path.write_text(csv_text(rows, header), encoding="utf-8")
    message = refused(["still", str(path)])
    assert column in message


@pytest.mark.parametrize("column", ["controller_time_ms", "host_time_s", "q_actual_deg_j3"])
@pytest.mark.parametrize(
    "cell", ["abc", "", '"1,5"', "--1", "0x10 ", "nan", "NaN", "inf", "-inf", "1e999"]
)
def test_a_bad_cell_is_refused(tmp_path: Path, column: str, cell: str) -> None:
    lines = csv_text(make_rows(200)).splitlines()
    names = lines[0].split(",")
    cells = lines[40].split(",")
    cells[names.index(column)] = cell
    lines[40] = ",".join(cells)
    path = tmp_path / "b.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    refused(["still", str(path)])


@pytest.mark.parametrize("column", ["qd_actual_deg_s_j6", "q_actual_deg_j1"])
def test_a_bad_cell_in_the_last_row_is_refused(tmp_path: Path, column: str) -> None:
    lines = csv_text(make_rows(200)).splitlines()
    names = lines[0].split(",")
    cells = lines[-1].split(",")
    cells[names.index(column)] = "nan"
    lines[-1] = ",".join(cells)
    path = tmp_path / "b.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    refused(["still", str(path)])


def test_a_short_row_is_refused(tmp_path: Path) -> None:
    lines = csv_text(make_rows(200)).splitlines()
    lines[30] = ",".join(lines[30].split(",")[:20])
    path = tmp_path / "s.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    refused(["still", str(path)])


def test_an_empty_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "e.csv"
    path.write_bytes(b"")
    refused(["still", str(path)])


def test_a_header_only_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "h.csv"
    path.write_text(csv_text([]), encoding="utf-8")
    refused(["still", str(path)])


def test_a_one_row_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "o.csv"
    path.write_text(csv_text(make_rows(1)), encoding="utf-8")
    refused(["moving", str(path), "--joint", "2"])


@pytest.mark.parametrize("mode", [["still"], ["moving", "--joint", "1"]])
def test_a_two_row_file_is_refused_in_both_modes(tmp_path: Path, mode: list[str]) -> None:
    path = tmp_path / "t.csv"
    path.write_text(csv_text(make_rows(2)), encoding="utf-8")
    refused([mode[0], str(path), *mode[1:]])


@pytest.mark.parametrize("mode", [["still"], ["moving", "--joint", "1"]])
@pytest.mark.parametrize("moving_arm", [False, True])
def test_a_recording_under_one_second_is_refused_in_both_modes(
    tmp_path: Path, mode: list[str], moving_arm: bool
) -> None:
    # 0.7 s of rows with windows in them (joint 1 moving at 100 deg/s and reporting it, or still):
    # a pass here would be a pass because there was nothing to look at (ruling 109 a)
    joints = {1: constant(100.0)} if moving_arm else {}
    path = write_csv(tmp_path / "short.csv", make_rows(100, joints=joints))
    message = refused([mode[0], str(path), *mode[1:]])
    assert "short.csv" in message


def test_just_under_and_just_over_one_second_by_the_controllers_clock(tmp_path: Path) -> None:
    # the specification pins "less than 1.0 s is refused"; exactly 1.000 s is not tested because
    # the sum of the steps in floating point may land an ulp either side of it
    under = write_csv(tmp_path / "u.csv", make_rows(143, step_ms=7.0))  # 142 steps = 0.994 s
    refused(["still", str(under)])
    over = write_csv(tmp_path / "o.csv", make_rows(145, step_ms=7.0))  # 144 steps = 1.008 s
    assert check(["still", str(over)]).result == "Result: PASS"


def test_a_recording_without_any_window_is_refused_however_long(tmp_path: Path) -> None:
    # rows one second apart: five rows cover 4 s but no row has a window (a window needs two
    # rows 0.19 to 0.2 s apart)
    rows = make_rows(5, step_ms=1000.0)
    assert covered_ms([r[0] for r in rows]) == 4000.0
    assert not has_window([r[0] for r in rows])
    path = write_csv(tmp_path / "sparse.csv", rows)
    for mode in (["still"], ["moving", "--joint", "3"]):
        message = refused([mode[0], str(path), *mode[1:]])
        assert "window" in message.lower() or "measure" in message.lower()


def test_rows_just_outside_the_window_span_have_no_window(tmp_path: Path) -> None:
    # rows 0.3 s apart: a pair is 0.3 s (over 0.2), a row alone is 0 s: no window anywhere
    path = write_csv(tmp_path / "wide.csv", make_rows(8, step_ms=300.0))
    refused(["still", str(path)])


def test_a_clock_set_back_does_not_shorten_the_length_nor_join_the_two_stretches(
    tmp_path: Path,
) -> None:
    # 0.7 s, then the clock steps back an hour, then 0.7 s more; joint 1 is 40 deg further on
    # after the step. Length: 1.386 s (the sum of the forward steps; first-to-last would be about
    # -3600 s and would refuse the file). No window spans the step: nothing moved.
    first = [10_000_000.0 + 7 * k for k in range(100)]
    second = [6_400_000.0 + 7 * k for k in range(100)]
    rows = make_rows(200, times_ms=first + second)
    rows = [
        (r[0], r[1], [REST_Q[0] + (40.0 if i >= 100 else 0.0), *list(r[2][1:])], r[3])
        for i, r in enumerate(rows)
    ]
    path = write_csv(tmp_path / "back.csv", rows)
    report = check(["still", str(path)])
    assert report.result == "Result: PASS", report.text
    assert float(report.first[2]) == pytest.approx(1.386, abs=1e-3)
    assert report.figures(1)[:2] == (0.0, 0.0)
    # and a clock set back so that the forward steps add up to under 1 s IS refused
    short = write_csv(tmp_path / "back_short.csv", rows[:60] + rows[100:160])
    refused(["still", str(short)])


def test_a_file_with_a_blank_line_at_the_end_is_accepted(tmp_path: Path) -> None:
    path = tmp_path / "b.csv"
    path.write_text(csv_text(make_rows(200)) + "\n\n", encoding="utf-8")
    assert check(["still", str(path)]).result == "Result: PASS"


def test_a_file_with_windows_line_ends_is_accepted(tmp_path: Path) -> None:
    path = tmp_path / "w.csv"
    path.write_bytes(csv_text(make_rows(200)).replace("\n", "\r\n").encode("utf-8"))
    assert check(["still", str(path)]).result == "Result: PASS"


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["frobnicate", "x.csv"],
        ["still"],
        ["moving", "x.csv"],
        ["moving", "x.csv", "--joint", "0"],
        ["moving", "x.csv", "--joint", "7"],
        ["moving", "x.csv", "--joint", "-1"],
        ["moving", "x.csv", "--joint", "two"],
        ["moving", "x.csv", "--joint", "2.5"],
        ["moving", "x.csv", "--joint"],
        ["still", "x.csv", "--bogus"],
        ["still", "a.csv", "b.csv"],
    ],
)
def test_invalid_options_exit_2_without_a_traceback(argv: list[str]) -> None:
    code, out, err = run_tool(argv)
    assert code == 2, (out, err)
    assert out == ""
    assert "Traceback" not in err
    assert err.isascii()
    assert err.strip()


@pytest.mark.parametrize("joint", ["1", "6"])
def test_valid_joint_numbers_at_the_ends_are_accepted(tmp_path: Path, joint: str) -> None:
    report = check(["moving", str(still_file(tmp_path)), "--joint", joint])
    assert report.verdicts[int(joint) - 1] == "DID NOT MOVE"


# ---------------------------------------------------------------- 5. output


def test_output_shape_for_both_modes_and_exit_code(tmp_path: Path) -> None:
    for argv in (
        ["still", str(still_file(tmp_path))],
        ["moving", str(moving_file(tmp_path, {1: constant(7.0)})), "--joint", "1"],
        ["moving", str(moving_file(tmp_path, {1: constant(7.0)})), "--joint", "2"],
        ["still", str(moving_file(tmp_path, {1: constant(7.0)}))],
    ):
        report = check(argv)  # checks lines, ASCII and that the exit code matches the last line
        assert report.text.endswith(report.result + "\n")


def test_the_tool_does_not_depend_on_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = still_file(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert check(["still", str(path)]).result == "Result: PASS"


# ---------------------------------------------------------------- ruling 115(c): the search range


PERIODS_MS = [4.0, 8.0, 10.0, 20.0]


def search_rows_of(step_ms: float) -> int:
    return round(400.0 / step_ms)  # K = 100, 50, 40, 20 (0.4 s over the row period)


def jog_rows(step_ms: float, delay_s: float, top: float = 5.0) -> list:  # type: ignore[type-arg]
    return make_rows(int(6000.0 / step_ms), step_ms=step_ms, joints={5: jog(top, delay_s=delay_s)})


def test_the_search_rows_are_0_4_s_over_the_row_period() -> None:
    assert [search_rows_of(p) for p in PERIODS_MS] == [100, 50, 40, 20]


@pytest.mark.parametrize("step_ms", PERIODS_MS)
@pytest.mark.parametrize("sign", [1.0, -1.0])
@pytest.mark.parametrize("delay_ms", [300, 360])
def test_a_delay_under_0_4_s_is_found_at_every_row_period(
    tmp_path: Path, step_ms: float, sign: float, delay_ms: int
) -> None:
    rows = jog_rows(step_ms, sign * delay_ms / 1000.0)
    k = search_rows_of(step_ms)
    want = reference(rows, (5,))[4]
    assert want.found
    assert abs(want.shift or 0) < k
    report = check(["moving", str(write_csv(tmp_path / "m.csv", rows)), "--joint", "5"])
    got = report.delay_ms(5)
    assert got is not None, report.text
    assert abs(got - sign * delay_ms) <= max(step_ms, 8.0), report.text
    assert got == want.delay_ms
    # more than 200 ms: found, and a failure for being too late
    assert report.verdicts[4] == "DIFFERENT", report.text
    assert measure_rows(rows)[4].delay_found is True


@pytest.mark.parametrize("step_ms", PERIODS_MS)
@pytest.mark.parametrize("delay_ms", [400, 450, 600, -400, -450, -600])
def test_a_delay_of_0_4_s_or_more_is_not_found_at_any_row_period(
    tmp_path: Path, step_ms: float, delay_ms: int
) -> None:
    """The edge rule uses K of the recording's own row period: the best shift is at -K or +K."""
    rows = jog_rows(step_ms, delay_ms / 1000.0)
    k = search_rows_of(step_ms)
    want = reference(rows, (5,))[4]
    assert abs(want.shift or 0) == k
    assert not want.found
    assert max(abs(c) for c in (want.costs or {})) == k  # nothing was searched beyond K
    j5 = measure_rows(rows)[4]
    assert abs(j5.shift_rows) == k
    assert j5.delay_found is False
    report = check(["moving", str(write_csv(tmp_path / "m.csv", rows)), "--joint", "5"])
    assert report.lines[4][7] == "delay not found", report.text
    assert report.delay_ms(5) is None
    assert report.verdicts[4] == "DIFFERENT"
    assert report.result == "Result: FAIL"


@pytest.mark.parametrize("step_ms", PERIODS_MS)
def test_a_lead_within_200_ms_passes_and_is_labelled_at_every_row_period(
    tmp_path: Path, step_ms: float
) -> None:
    rows = jog_rows(step_ms, -0.1)
    report = check(["moving", str(write_csv(tmp_path / "m.csv", rows)), "--joint", "5"])
    assert report.lines[4][7].startswith("leads by "), report.text
    assert report.verdicts[4] == "ok", report.text


# ---------------------------------------------------------------- ruling 115(c): REPORTS SPEED


@pytest.mark.parametrize(
    ("held", "other"), [(h, o) for h in (1, 4) for o in (1, 2, 3, 4, 5, 6) if o != h]
)
@pytest.mark.parametrize("speed", [0.3, -0.3, 2.0])
def test_a_joint_that_did_not_move_but_reports_a_speed_over_0_25_fails_the_result(
    tmp_path: Path, held: int, other: int, speed: float
) -> None:
    report = moving(tmp_path, held, {held: jog(5.0), other: lambda _t, v=speed: (0.0, v)})
    assert report.verdicts[held - 1] == "ok", report.text
    want = ["did not move"] * 6
    want[held - 1] = "ok"
    want[other - 1] = "REPORTS SPEED"
    assert report.verdicts == want, report.text
    assert report.result == "Result: FAIL"
    assert report.code == 1


@pytest.mark.parametrize("speed", [0.25, -0.25, 0.2499, 0.1])
def test_a_joint_that_did_not_move_and_reports_up_to_0_25_passes(
    tmp_path: Path, speed: float
) -> None:
    report = moving(tmp_path, 3, {3: jog(5.0), 5: lambda _t, v=speed: (0.0, v)})
    assert report.verdicts == ["did not move", "did not move", "ok", *["did not move"] * 3]
    assert report.verdicts[4] == "did not move", report.text
    assert report.result == "Result: PASS"


def test_just_over_0_25_deg_s_is_reports_speed(tmp_path: Path) -> None:
    report = moving(tmp_path, 3, {3: jog(5.0), 5: lambda _t: (0.0, 0.2501)})
    assert report.verdicts[4] == "REPORTS SPEED", report.text
    assert report.result == "Result: FAIL"


def test_the_held_joint_reporting_a_high_speed_is_not_reports_speed(tmp_path: Path) -> None:
    report = moving(tmp_path, 2, {2: jog(18.0)})
    assert report.figures(2)[0] > 10.0
    assert report.verdicts == ["did not move", "ok", *["did not move"] * 4], report.text
    assert report.result == "Result: PASS"


def test_a_joint_that_moved_is_moved_not_reports_speed(tmp_path: Path) -> None:
    report = moving(tmp_path, 3, {3: jog(5.0), 5: jog(5.0)})
    assert report.verdicts[4] == "MOVED", report.text
    assert report.result == "Result: FAIL"


def test_the_constants_are_named_in_the_module() -> None:
    # tools.md 11: "the three limits and the 0.3 deg/s and 0.2 s constants are named constants"
    values = [v for k, v in vars(check_speeds).items() if k.isupper() and isinstance(v, float)]
    for wanted in (0.25, 0.3, 0.2, 0.8, 1.25):
        assert wanted in values


# ---------------------------------------------------------------- 6. wrappers


def test_the_sh_wrapper_calls_the_module_and_passes_arguments_through() -> None:
    path = ROOT / "scripts" / "check_speeds.sh"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("#!/bin/sh")
    assert "-m backend.tools.check_speeds" in text
    assert '"$@"' in text
    assert ".venv/bin/python" in text
    assert path.stat().st_mode & 0o111


def test_the_bat_wrapper_calls_the_module_and_passes_arguments_through() -> None:
    path = ROOT / "scripts" / "check_speeds.bat"
    raw = path.read_bytes()
    assert b"\r\n" in raw
    assert raw.count(b"\n") == raw.count(b"\r\n")
    text = raw.decode("utf-8")
    assert "-m backend.tools.check_speeds %*" in text
    assert r".venv\Scripts\python.exe" in text
    assert "Run scripts\\setup.bat first." in text
    assert "CR3_NO_PAUSE" in text
    assert "pause" in text
    assert "Exit code" in text
