"""T5.22 tests: `check_speeds` (tools.md 11), black box, on synthetic recordings.

Expected figures come from `tests/speedutil.reference`, a separate plain implementation of the
specification text, and from hand arithmetic in the small cases.
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from backend.tools import check_speeds
from tests.speedutil import (
    HEADER,
    REQUIRED,
    REST_Q,
    JointFn,
    Report,
    check,
    constant,
    csv_text,
    make_rows,
    reference,
    run_tool,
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
    # "the median of the ratios", two of them: the conventional median is their mean (0.9444).
    # The specification does not say what an even count gives; record what the tool does.
    assert j1.typical_ratio is not None
    assert 8.0 / 9.0 - 1e-9 <= j1.typical_ratio <= 1.0 + 1e-9
    assert j1.typical_ratio == pytest.approx((1.0 + 8.0 / 9.0) / 2.0)
    for other in figures[1:]:
        assert other.moved is False
        assert other.typical_ratio is None
        assert other.reported_up_to_deg_s == 0.0


def test_the_median_ratio_of_an_odd_count_is_the_middle_one() -> None:
    # rows every 100 ms, 0 to 400: windows end at rows 2, 3, 4 (three windows).
    q1 = [0.0, 1.0, 2.0, 4.0, 6.0]  # window rates 10, 15, 20
    v1 = [0.0, 0.0, 10.0, 10.0, 10.0]  # means 10/3, 20/3, 30/3 = 3.333, 6.667, 10
    figures = check_speeds.measure(
        [0.0, 0.1, 0.2, 0.3, 0.4], [q1] + [[0.0] * 5] * 5, [v1] + [[0.0] * 5] * 5
    )
    # ratios: 0.3333, 0.4444, 0.5 -> middle 0.4444
    assert figures[0].typical_ratio == pytest.approx(4.0 / 9.0)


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


def test_a_recording_shorter_than_one_window_has_no_windows(tmp_path: Path) -> None:
    # 90 ms of rows, joint 1 moving at 100 deg/s and reported so. Nothing qualifies.
    rows = make_rows(13, joints={1: constant(100.0)})  # 12 steps of 7 ms = 84 ms
    path = write_csv(tmp_path / "short.csv", rows)
    still = check(["still", str(path)])
    moving = check(["moving", str(path), "--joint", "1"])
    # the specification: a joint with no qualifying window did not move
    assert still.result == "Result: PASS"  # vacuous: the arm was MOVING in this file
    assert still.verdicts == ["ok"] * 6
    assert moving.result == "Result: FAIL"
    assert moving.verdicts[0] == "DID NOT MOVE"


def test_a_clock_that_goes_backwards_restarts_the_windows(tmp_path: Path) -> None:
    # joint 1 is 50 deg further on after the jump: no window may span it
    first = [1_000_000.0 + 7 * k for k in range(60)]
    second = [100.0 + 7 * k for k in range(60)]
    times = first + second
    rows = make_rows(len(times), times_ms=times)
    rows = [
        (r[0], r[1], [REST_Q[0] + (50.0 if i >= 60 else 0.0), *list(r[2][1:])], r[3])
        for i, r in enumerate(rows)
    ]
    figures = measure_rows(rows)
    assert figures[0].measured_up_to_deg_s == 0.0
    assert figures[0].moved is False
    path = write_csv(tmp_path / "jump.csv", rows)
    assert check(["still", str(path)]).result == "Result: PASS"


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


def test_opposite_sign_windows_are_counted() -> None:
    # joint 1 rises at 1 deg/s, but the reported speed is negative in the last 15 rows
    count = 120
    rows = make_rows(count, joints={1: constant(1.0)})
    rows = [
        (r[0], r[1], r[2], [-1.0 if i >= count - 15 else 1.0, *list(r[3][1:])])
        for i, r in enumerate(rows)
    ]
    j = measure_rows(rows)[0]
    assert j.opposite_windows == reference(rows)[0].opposite
    assert j.opposite_windows >= 1
    # the window of 29 rows ending at the last row holds 15 negative and 14 positive speeds;
    # the one before it 14 and 15; so exactly one window is opposite
    assert j.opposite_windows == 1


def test_opposite_sign_with_a_falling_angle() -> None:
    rows = make_rows(100, joints={4: constant(-2.0, 2.0)})  # falls, reported positive
    j = measure_rows(rows)[3]
    assert j.opposite_windows > 0
    assert j.typical_ratio == pytest.approx(1.0, rel=1e-6)  # the ratio uses absolute speeds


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
        assert report.figures(joint) == (0.0, 0.0, 0.0, "n/a", 0)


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


def moving(tmp_path: Path, joint: int, joints: dict[int, JointFn], count: int = 300) -> Report:
    path = write_csv(tmp_path / "m.csv", make_rows(count, joints=joints))
    return check(["moving", str(path), "--joint", str(joint)])


@pytest.mark.parametrize("joint", JOINTS)
@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_the_jogged_joint_passes_when_reported_matches_in_both_directions(
    tmp_path: Path, joint: int, sign: float
) -> None:
    report = moving(tmp_path, joint, {joint: constant(sign * 6.0)})
    assert report.result == "Result: PASS"
    assert report.code == 0
    want = ["did not move"] * 6
    want[joint - 1] = "ok"
    assert report.verdicts == want
    reported, measured, diff, ratio, opposite = report.figures(joint)
    assert (reported, measured, diff, ratio, opposite) == (6.0, 6.0, 0.0, "1.00", 0)


@pytest.mark.parametrize("joint", JOINTS)
def test_a_wrong_joint_number_fails_for_each_joint(tmp_path: Path, joint: int) -> None:
    other = joint % 6 + 1
    report = moving(tmp_path, joint, {other: constant(6.0)})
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


def test_another_joint_moving_as_well_fails_even_if_the_target_is_fine(tmp_path: Path) -> None:
    report = moving(tmp_path, 2, {2: constant(6.0), 5: constant(2.0)})
    assert report.verdicts[1] == "ok"
    assert report.verdicts[4] == "MOVED"
    assert report.result == "Result: FAIL"


def test_a_very_slow_creep_of_another_joint_is_not_movement(tmp_path: Path) -> None:
    report = moving(tmp_path, 2, {2: constant(6.0), 5: constant(0.2, 0.2)})
    assert report.verdicts[4] == "did not move"
    assert report.result == "Result: PASS"


def test_difference_limit_just_under_and_just_over_0_25(tmp_path: Path) -> None:
    # 100 deg/s so that the ratio stays at 1.00 and only the difference can fail
    assert moving(tmp_path, 1, {1: constant(100.0, 100.24)}).verdicts[0] == "ok"
    assert moving(tmp_path, 1, {1: constant(100.0, 99.76)}).verdicts[0] == "ok"
    over = moving(tmp_path, 1, {1: constant(100.0, 100.26)})
    assert over.verdicts[0] == "DIFFERENT"
    assert over.result == "Result: FAIL"
    assert moving(tmp_path, 1, {1: constant(100.0, 99.74)}).verdicts[0] == "DIFFERENT"


def test_ratio_limit_just_under_0_8(tmp_path: Path) -> None:
    # rate 1.0: reported 0.79 is 0.21 away (inside 0.25) but the ratio is 0.79
    assert moving(tmp_path, 3, {3: constant(1.0, 0.81)}).verdicts[2] == "ok"
    low = moving(tmp_path, 3, {3: constant(1.0, 0.79)})
    assert low.verdicts[2] == "DIFFERENT"
    assert low.result == "Result: FAIL"
    assert float(low.lines[2][5]) == pytest.approx(0.79, abs=0.006)


def test_ratio_limit_just_over_1_25(tmp_path: Path) -> None:
    # rate 0.9: reported 1.14 is 0.24 away but the ratio is 1.267
    assert moving(tmp_path, 3, {3: constant(0.9, 1.1)}).verdicts[2] == "ok"
    high = moving(tmp_path, 3, {3: constant(0.9, 1.14)})
    assert high.verdicts[2] == "DIFFERENT"
    assert high.result == "Result: FAIL"


def test_one_opposite_window_alone_fails(tmp_path: Path) -> None:
    count = 120
    rows = make_rows(count, joints={1: constant(1.0)})
    rows = [
        (r[0], r[1], r[2], [-1.0 if i >= count - 15 else 1.0, *list(r[3][1:])])
        for i, r in enumerate(rows)
    ]
    report = check(["moving", str(write_csv(tmp_path / "o.csv", rows)), "--joint", "1"])
    assert report.figures(1)[4] == 1
    assert report.figures(1)[2] == pytest.approx(0.0, abs=1e-3)  # difference fine
    assert report.figures(1)[3] == "1.00"  # ratio fine
    assert report.verdicts[0] == "DIFFERENT"
    assert report.result == "Result: FAIL"


def test_the_median_ratio_hides_a_short_bad_stretch_but_the_difference_does_not(
    tmp_path: Path,
) -> None:
    def fn(t: float) -> tuple[float, float]:
        return 10.0 * t, (5.0 if 1.0 <= t <= 1.3 else 10.0)

    report = moving(tmp_path, 1, {1: fn})
    assert report.figures(1)[3] == "1.00"
    assert report.verdicts[0] == "DIFFERENT"


def trapezoid(
    top_deg_s: float, ramp_s: float, total_s: float, *, start_s: float = 0.5, delay_s: float = 0.0
) -> JointFn:
    """A jog: speed ramps up over `ramp_s`, cruises, ramps down; the reported speed is the true
    derivative of the angle, delayed by `delay_s`."""
    accel = top_deg_s / ramp_s

    def speed(u: float) -> float:
        if u <= 0.0 or u >= total_s:
            return 0.0
        if u < ramp_s:
            return accel * u
        if u > total_s - ramp_s:
            return accel * (total_s - u)
        return top_deg_s

    def angle(u: float) -> float:
        u = min(max(u, 0.0), total_s)
        if u < ramp_s:
            return 0.5 * accel * u * u
        done = 0.5 * accel * ramp_s * ramp_s
        if u <= total_s - ramp_s:
            return done + top_deg_s * (u - ramp_s)
        cruise = top_deg_s * (total_s - 2 * ramp_s)
        w = u - (total_s - ramp_s)
        return done + cruise + top_deg_s * w - 0.5 * accel * w * w

    return lambda t: (angle(t - start_s), speed(t - start_s - delay_s))


@pytest.mark.parametrize("top", [0.9, 18.0])
@pytest.mark.parametrize("sign", [1, -1])
def test_a_trapezoid_jog_with_exact_reported_speed_passes(
    tmp_path: Path, top: float, sign: int
) -> None:
    base = trapezoid(top, 0.3, 3.0)
    fn: JointFn = lambda t: (sign * base(t)[0], sign * base(t)[1])  # noqa: E731
    path = write_csv(tmp_path / "t.csv", make_rows(1000, step_ms=8.0, joints={6: fn}))
    report = check(["moving", str(path), "--joint", "6"])
    assert report.result == "Result: PASS", report.text
    assert report.verdicts[5] == "ok"


@pytest.mark.parametrize("top", [0.9, 18.0])
def test_a_reported_speed_100_ms_late_is_reported_as_the_tool_sees_it(
    tmp_path: Path, top: float, capsys: pytest.CaptureFixture[str]
) -> None:
    # Information for the reviewer: a real controller might report the speed a little late.
    # The specification does not fix the outcome, so only the output's shape is asserted.
    fn = trapezoid(top, 0.3, 3.0, delay_s=0.1)
    path = write_csv(tmp_path / "late.csv", make_rows(1000, step_ms=8.0, joints={6: fn}))
    report = check(["moving", str(path), "--joint", "6"])
    with capsys.disabled():
        print(f"\n[delay 100 ms, top {top} deg/s] {report.lines[5][0]}  -> {report.result}")
    assert report.verdicts[5] in ("ok", "DIFFERENT")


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
    rows = make_rows(100)
    path = tmp_path / "c.csv"
    path.write_text(csv_text(rows, header), encoding="utf-8")
    message = refused(["still", str(path)])
    assert column in message


@pytest.mark.parametrize("column", ["controller_time_ms", "host_time_s", "q_actual_deg_j3"])
@pytest.mark.parametrize(
    "cell", ["abc", "", '"1,5"', "--1", "0x10 ", "nan", "NaN", "inf", "-inf", "1e999"]
)
def test_a_bad_cell_is_refused(tmp_path: Path, column: str, cell: str) -> None:
    lines = csv_text(make_rows(100)).splitlines()
    names = lines[0].split(",")
    cells = lines[40].split(",")
    cells[names.index(column)] = cell
    lines[40] = ",".join(cells)
    path = tmp_path / "b.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    refused(["still", str(path)])


@pytest.mark.parametrize("column", ["qd_actual_deg_s_j6", "q_actual_deg_j1"])
def test_a_bad_cell_in_the_last_row_is_refused(tmp_path: Path, column: str) -> None:
    lines = csv_text(make_rows(100)).splitlines()
    names = lines[0].split(",")
    cells = lines[-1].split(",")
    cells[names.index(column)] = "nan"
    lines[-1] = ",".join(cells)
    path = tmp_path / "b.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    refused(["still", str(path)])


def test_a_short_row_is_refused(tmp_path: Path) -> None:
    lines = csv_text(make_rows(100)).splitlines()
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


def test_a_two_row_file_is_measured_not_refused(tmp_path: Path) -> None:
    path = tmp_path / "t.csv"
    path.write_text(csv_text(make_rows(2)), encoding="utf-8")
    code, text, _ = run_tool(["still", str(path)])
    assert code in (0, 1)
    assert text.splitlines()[-1] in ("Result: PASS", "Result: FAIL")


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
