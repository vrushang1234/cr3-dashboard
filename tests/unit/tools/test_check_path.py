"""T6.6 / T6.18 tests: `check_path` (tools.md 12, rulings 106, 107 and 109), black box, on synthetic
recordings with the recorder's real header.

Expected figures come from `tests/pathutil.reference_line` and `reference_drift`, a separate plain
implementation of the specification text, and from hand arithmetic in the small cases. Where the
specification is silent and the tool chose, the test says so and pins what the tool does; those
tests are collected under "interpretations" and listed in the tester's report.
"""

from __future__ import annotations

import math
import random
import re
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from backend.tools.check_path import PathRefused, measure_line
from tests.pathutil import (
    HEADER,
    REQUIRED,
    REST_Q,
    Row,
    Vec,
    check,
    csv_text,
    four_places,
    held_rows,
    line_rows,
    reference_drift,
    reference_line,
    reference_rest_range_mm,
    reference_window_spans_ms,
    refused,
    run_tool,
    times_ms,
    with_row,
    write_csv,
)

ROOT = Path(__file__).resolve().parents[3]
A: Vec = (100.0, 200.0, 300.0)
B: Vec = (200.0, 200.0, 300.0)  # 100 mm along x


def line_file(tmp_path: Path, rows: Sequence[Row], **kwargs: object) -> Path:
    return write_csv(tmp_path / "rec.csv", rows, **kwargs)  # type: ignore[arg-type]


def straight(**kwargs: object) -> list[Row]:
    return line_rows(A, B, **kwargs)  # type: ignore[arg-type]


def bump(delta_mm: float, at: float = 0.5) -> Callable[[float], Vec]:
    """A bend of `delta_mm` sideways (y) in the single moving row nearest to `at`."""
    return lambda u: (0.0, delta_mm if abs(u - at) < 0.002 else 0.0, 0.0)


def with_bump(delta_mm: float, *, a: Vec = A, b: Vec = B) -> list[Row]:
    """A straight move with exactly one row displaced sideways by `delta_mm` (so that the largest
    deviation is exactly `delta_mm` when a and b differ along x only)."""
    rows = line_rows(a, b)
    middle = len(rows) // 2
    x, y, z = rows[middle][1]
    return with_row(rows, middle, tcp=(x, y + delta_mm, z))


def figures(report_text: str) -> tuple[int, float, float, float]:
    """rows, move length, largest deviation, percent from a `line` report."""
    rows = int(re.search(r"(\d+) rows", report_text)[1])  # type: ignore[index]
    mms = re.findall(r"(\d+\.\d{3}) mm", report_text)
    percent = float(re.search(r"(\d+(?:\.\d+)?) ?%", report_text)[1])  # type: ignore[index]
    return rows, float(mms[0]), float(mms[1]), percent


def named_line(message: str) -> int:
    """The file line a refusal names (ruling 119(c): the header is line 1). The word before the
    number is not pinned, the number is."""
    found = re.findall(r"\b(?:line|row) (\d+)\b", message)
    assert len(found) == 1, message
    return int(found[0])


def drift_figures(report_text: str) -> tuple[float, float, int]:
    """tool movement (mm), largest joint change (deg), joint from a `drift` report."""
    mm = float(re.search(r"(\d+\.\d{3}) mm", report_text)[1])  # type: ignore[index]
    deg = re.search(r"(\d+\.\d{4}) deg", report_text)
    assert deg, report_text
    joint = int(re.search(r"joint (\d)", report_text)[1])  # type: ignore[index]
    return mm, float(deg[1]), joint


# ---------------------------------------------------------------- 1. figures of `line`


def test_a_straight_move_passes_and_the_figures_are_the_hand_figures(tmp_path: Path) -> None:
    rows = straight()
    report = check(["line", str(line_file(tmp_path, rows))])
    assert report.result == "PASS"
    n, move, deviation, _ = figures(report.text)
    assert n == len(rows)
    assert move == 100.0
    assert deviation == 0.0


def test_a_move_bent_by_one_row_gives_that_deviation_at_that_place(tmp_path: Path) -> None:
    """A=(100,200,300), B=(200,200,300); the row at 50 % is 2.5 mm to the side: the deviation is
    exactly 2.5 mm (hand arithmetic), and it lies at 50 % of the way."""
    rows = with_bump(2.5)
    middle = len(rows) // 2
    expected_percent = 100.0 * smooth_u(rows, middle)
    report = check(["line", str(line_file(tmp_path, rows))])
    assert report.result == "FAIL"
    _, move, deviation, percent = figures(report.text)
    assert move == 100.0
    assert deviation == 2.5
    assert percent == pytest.approx(expected_percent, abs=0.5 + 1e-9)


def smooth_u(rows: Sequence[Row], index: int) -> float:
    """Hand arithmetic: u of a row of a move along x from 100 to 200."""
    return (rows[index][1][0] - 100.0) / 100.0


def test_the_deviation_is_the_distance_to_the_line_in_three_dimensions(tmp_path: Path) -> None:
    """A move along (3, 4, 12)/13 for 130 mm; one row is 1.5 mm off in a direction perpendicular
    to it: the distance is 1.5 mm exactly."""
    a = (10.0, 20.0, 30.0)
    b = (10.0 + 30.0, 20.0 + 40.0, 30.0 + 120.0)  # 130 mm
    rows = line_rows(a, b)
    middle = len(rows) // 2
    x, y, z = rows[middle][1]
    perp = (4.0 / 5.0, -3.0 / 5.0, 0.0)  # dot (3,4,12) = 0
    rows = with_row(rows, middle, tcp=(x + 1.5 * perp[0], y + 1.5 * perp[1], z))
    report = check(["line", str(line_file(tmp_path, rows))])
    _, move, deviation, _ = figures(report.text)
    assert move == 130.0
    assert deviation == pytest.approx(1.5, abs=0.0006)


def test_a_path_that_runs_past_the_end_is_measured_to_the_end_point(tmp_path: Path) -> None:
    """The clamp of `u`: a row 5 mm beyond B along the line is 5 mm from B, not on the line."""
    rows = line_rows(A, B)
    middle = len(rows) // 2
    rows = with_row(rows, middle, tcp=(205.0, 200.0, 300.0))
    report = check(["line", str(line_file(tmp_path, rows))])
    assert report.result == "FAIL"
    _, _, deviation, percent = figures(report.text)
    assert deviation == 5.0
    assert percent == 100.0


def test_a_path_that_starts_behind_the_start_point_is_measured_to_the_start_point(
    tmp_path: Path,
) -> None:
    rows = line_rows(A, B)
    middle = len(rows) // 2
    rows = with_row(rows, middle, tcp=(96.0, 200.0, 300.0))
    report = check(["line", str(line_file(tmp_path, rows))])
    assert report.result == "FAIL"
    _, _, deviation, percent = figures(report.text)
    assert deviation == 4.0
    assert percent == 0.0


def test_a_two_leg_path_is_not_a_line(tmp_path: Path) -> None:
    """A to C to B with C 30 mm off the line: the largest deviation is about 30 mm and it fails.
    (A path that passes only if the end points are on one line would be a wrong pass.)"""
    c = (150.0, 230.0, 300.0)
    first = line_rows(A, c, rest_s=0.5, move_s=1.0)
    second = line_rows(c, B, rest_s=0.0, move_s=1.0)
    base = first[-1][0] + 8 - second[0][0]
    rows = first[:-1] + [(ms + base, pos, d, q) for ms, pos, d, q in second]
    # rest at the end of `second` is 0 s long: add 0.5 s of rest at B
    last_ms = rows[-1][0]
    rows += [(last_ms + 8 * k, B, 0.0, REST_Q) for k in range(1, 70)]
    report = check(["line", str(line_file(tmp_path, rows))])
    assert report.result == "FAIL"
    assert figures(report.text)[2] > 25.0


@given(
    seed=st.integers(0, 2**31),
    length=st.floats(20.5, 400.0),
    amplitude=st.floats(0.0, 3.0),
    move_s=st.floats(0.4, 4.0),
    rest_s=st.floats(0.3, 1.0),  # the windows are 0.25 s; the margin covers a row 16 ms short
    step_ms=st.integers(4, 16),
    start_ms=st.sampled_from([0, 1_000_000, 1_700_000_000_000]),
    uneven=st.booleans(),
    four=st.booleans(),
    wave=st.sampled_from(["sin1", "sin2", "none"]),
)
def test_property_the_figures_agree_with_the_reference_for_random_smooth_moves(
    seed: int,
    length: float,
    amplitude: float,
    move_s: float,
    rest_s: float,
    step_ms: int,
    start_ms: int,
    uneven: bool,
    four: bool,
    wave: str,
) -> None:
    rng = random.Random(seed)
    direction = [rng.gauss(0, 1) for _ in range(3)]
    n = math.sqrt(sum(c * c for c in direction))
    unit = tuple(c / n for c in direction)
    side = [rng.gauss(0, 1) for _ in range(3)]
    d = sum(s * u for s, u in zip(side, unit, strict=True))
    side = [s - d * u for s, u in zip(side, unit, strict=True)]
    m = math.sqrt(sum(c * c for c in side))
    perp = tuple(c / m for c in side)
    a = (rng.uniform(-300, 300), rng.uniform(-300, 300), rng.uniform(0, 400))
    b = (a[0] + length * unit[0], a[1] + length * unit[1], a[2] + length * unit[2])

    def bend(u: float) -> Vec:
        w = {
            "sin1": math.sin(math.pi * u),
            "sin2": math.sin(2 * math.pi * u),
            "none": 0.0,
        }[wave]
        return (amplitude * w * perp[0], amplitude * w * perp[1], amplitude * w * perp[2])

    steps = [step_ms, step_ms + 1, max(1, step_ms - 2), 0, step_ms] if uneven else None
    rows = line_rows(
        a,
        b,
        rest_s=rest_s,
        move_s=move_s,
        step_ms=step_ms,
        start_ms=start_ms,
        bend=bend,
        steps=steps,
    )
    text = csv_text(rows, fmt=four_places if four else repr)
    ref = reference_line(text)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "rec.csv"
        path.write_bytes(text.encode("utf-8"))
        limit = 1.0
        code, out, err = run_tool(["line", str(path)])
    assert err == ""
    lines = out.splitlines()
    if code == 1 and len(lines) == 1:
        # Allowed only where a rest window is too thin to show rest: under two rows or under
        # 0.19 s (the tool's guard; uneven steps can leave a window so). Never a pass.
        assert min(reference_window_spans_ms(text)) < 190, out
        return
    rows_n, move, deviation, percent = figures(out)
    assert rows_n == ref.rows == len(rows)
    assert move == pytest.approx(ref.move_mm, abs=0.0011)
    assert deviation == pytest.approx(ref.deviation_mm, abs=0.0011)
    assert any(abs(percent - p) <= 0.5 + 1e-6 for p in ref.near_max_percents), (
        percent,
        ref.near_max_percents,
    )
    if abs(ref.deviation_mm - limit) > 1e-6:
        assert lines[-1] == ("Result: PASS" if ref.deviation_mm <= limit else "Result: FAIL")
        assert code == (0 if ref.deviation_mm <= limit else 1)


@given(
    seed=st.integers(0, 2**31),
    seconds=st.floats(10.1, 14.0),
    step_ms=st.integers(4, 16),
    start_ms=st.sampled_from([0, 1_000_000, 1_700_000_000_000]),
    scale_mm=st.floats(0.0, 3.0),
    scale_deg=st.floats(0.0, 0.3),
    four=st.booleans(),
)
def test_property_the_drift_figures_agree_with_the_reference(
    seed: int,
    seconds: float,
    step_ms: int,
    start_ms: int,
    scale_mm: float,
    scale_deg: float,
    four: bool,
) -> None:
    rng = random.Random(seed)
    base = held_rows(seconds, step_ms=step_ms, start_ms=start_ms)
    rows: list[Row] = []
    pos = (100.0, 200.0, 300.0)
    q = list(REST_Q)
    for ms, _, drag, _ in base:
        pos = tuple(p + rng.gauss(0, scale_mm / 150.0) for p in pos)  # type: ignore[assignment]
        q = [angle + rng.gauss(0, scale_deg / 150.0) for angle in q]
        rows.append((ms, pos, drag, list(q)))  # type: ignore[arg-type]
    text = csv_text(rows, fmt=four_places if four else repr)
    ref = reference_drift(text)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "rec.csv"
        path.write_bytes(text.encode("utf-8"))
        code, out, err = run_tool(["drift", str(path)])
    assert err == ""
    mm, deg, joint = drift_figures(out)
    assert mm == pytest.approx(ref.move_mm, abs=0.0011)
    assert deg == pytest.approx(ref.joint_deg, abs=0.00011)
    assert joint == ref.joint
    assert int(re.search(r"(\d+) rows", out)[1]) == ref.window_rows  # type: ignore[index]
    passes = ref.move_mm <= 2.0 and ref.joint_deg <= 0.2
    clear = abs(ref.move_mm - 2.0) > 1e-6 and abs(ref.joint_deg - 0.2) > 1e-6
    if clear:
        assert code == (0 if passes else 1)
        assert out.splitlines()[-1] == ("Result: PASS" if passes else "Result: FAIL")


# ---------------------------------------------------------------- 2. limits just inside and outside


@pytest.mark.parametrize(
    ("delta", "limit_args", "verdict"),
    [
        (0.999, [], "PASS"),
        (1.0, [], "PASS"),  # at most 1.0
        (1.001, [], "FAIL"),
        (0.099, ["--max-mm", "0.1"], "PASS"),
        (0.1, ["--max-mm", "0.1"], "PASS"),
        (0.101, ["--max-mm", "0.1"], "FAIL"),
        (3.0, ["--max-mm", "3"], "PASS"),
        (3.001, ["--max-mm", "3"], "FAIL"),
        (9.999, ["--max-mm", "10"], "PASS"),
        (10.0, ["--max-mm", "10"], "PASS"),
        (10.001, ["--max-mm", "10"], "FAIL"),
    ],
)
def test_the_line_limit_just_inside_and_just_outside(
    tmp_path: Path, delta: float, limit_args: list[str], verdict: str
) -> None:
    rows = with_bump(delta)
    report = check(["line", str(line_file(tmp_path, rows)), *limit_args])
    assert report.result == verdict


@pytest.mark.parametrize(
    ("shift_mm", "extra", "verdict"),
    [
        (1.999, [], "PASS"),
        (2.0, [], "PASS"),
        (2.001, [], "FAIL"),
        (0.099, ["--max-mm", "0.1"], "PASS"),
        (0.101, ["--max-mm", "0.1"], "FAIL"),
        (49.9, ["--max-mm", "50"], "PASS"),
        (50.0, ["--max-mm", "50"], "PASS"),
        (50.1, ["--max-mm", "50"], "FAIL"),
    ],
)
def test_the_drift_distance_limit_just_inside_and_just_outside(
    tmp_path: Path, shift_mm: float, extra: list[str], verdict: str
) -> None:
    rows = held_rows(12.0)
    rows = with_row(rows, 700, tcp=(100.0 + shift_mm, 200.0, 300.0))  # at 5.6 s
    report = check(["drift", str(line_file(tmp_path, rows)), *extra])
    assert report.result == verdict


@pytest.mark.parametrize(
    ("deg", "extra", "verdict"),
    [
        (0.1999, [], "PASS"),
        (0.2, [], "PASS"),  # at most 0.2
        (0.2001, [], "FAIL"),
        (0.0099, ["--max-deg", "0.01"], "PASS"),
        (0.01, ["--max-deg", "0.01"], "PASS"),
        (0.0101, ["--max-deg", "0.01"], "FAIL"),
        (5.0, ["--max-deg", "5"], "PASS"),
        (5.01, ["--max-deg", "5"], "FAIL"),
    ],
)
def test_the_drift_angle_limit_just_inside_and_just_outside(
    tmp_path: Path, deg: float, extra: list[str], verdict: str
) -> None:
    rows = held_rows(12.0)
    q = list(REST_Q)
    q[3] += deg  # joint 4; the tool position does not change, so only the angle decides
    rows = with_row(rows, 700, q=q)
    report = check(["drift", str(line_file(tmp_path, rows)), *extra])
    assert report.result == verdict


def test_each_drift_limit_alone_fails_the_check(tmp_path: Path) -> None:
    rows = with_row(held_rows(12.0), 700, tcp=(103.0, 200.0, 300.0))  # 3 mm, angles still
    report = check(["drift", str(line_file(tmp_path, rows))])
    assert report.result == "FAIL"
    mm, deg, _ = drift_figures(report.text)
    assert (mm, deg) == (3.0, 0.0)
    q = list(REST_Q)
    q[5] += 0.5
    rows = with_row(held_rows(12.0), 700, q=q)  # angle 0.5 deg, tool still
    report = check(["drift", str(line_file(tmp_path, rows))])
    assert report.result == "FAIL"
    mm, deg, joint = drift_figures(report.text)
    assert (mm, deg, joint) == (0.0, 0.5, 6)


def test_the_two_drift_limits_are_independent_options(tmp_path: Path) -> None:
    rows = with_row(held_rows(12.0), 700, tcp=(103.0, 200.0, 300.0))
    path = line_file(tmp_path, rows)
    assert check(["drift", str(path), "--max-mm", "3"]).result == "PASS"
    assert check(["drift", str(path), "--max-mm", "2.9"]).result == "FAIL"
    q = list(REST_Q)
    q[0] += 0.3
    path2 = line_file(tmp_path, with_row(held_rows(12.0), 700, q=q))
    assert check(["drift", str(path2), "--max-deg", "0.3"]).result == "PASS"
    assert check(["drift", str(path2), "--max-deg", "0.29"]).result == "FAIL"


def test_the_joint_named_is_the_joint_that_changed_most(tmp_path: Path) -> None:
    q = list(REST_Q)
    q[1] += 0.05
    q[4] += 0.15
    rows = with_row(held_rows(12.0), 300, q=q)
    report = check(["drift", str(line_file(tmp_path, rows))])
    _, deg, joint = drift_figures(report.text)
    assert (deg, joint) == (0.15, 5)


def test_a_negative_angle_change_counts_by_its_size(tmp_path: Path) -> None:
    q = list(REST_Q)
    q[2] -= 0.25
    rows = with_row(held_rows(12.0), 300, q=q)
    report = check(["drift", str(line_file(tmp_path, rows))])
    _, deg, joint = drift_figures(report.text)
    assert (deg, joint, report.result) == (0.25, 3, "FAIL")


def test_the_rest_limit_of_a_line_recording_is_0_05_mm_per_coordinate(tmp_path: Path) -> None:
    """Step 1: at the start 0.25 s no tcp coordinate changes by more than 0.05 mm. A window whose
    x spans 0.0 to 0.05 mm is at rest; one that spans 0.051 is not. Each coordinate, each end."""
    for axis in range(3):
        for end in ("start", "end"):
            for span, ok in ((0.05, True), (0.0501, False), (0.04, True), (0.06, False)):
                rows = straight()
                index = 5 if end == "start" else len(rows) - 6
                x, y, z = rows[index][1]
                p = [x, y, z]
                p[axis] += span
                rows = with_row(rows, index, tcp=(p[0], p[1], p[2]))
                path = line_file(tmp_path, rows)
                code, out, _ = run_tool(["line", str(path)])
                if ok:
                    assert code == 0, (axis, end, span, out)
                else:
                    assert code == 1, (axis, end, span, out)
                    assert out == (
                        "The recording must start before the move and end after it "
                        f"(the arm was moving at its {end}).\n"
                    )


# ---------------------------------------------------------------- 3. refusals of the file


def test_a_file_that_does_not_exist_is_refused_with_one_line(tmp_path: Path) -> None:
    for mode in ("line", "drift"):
        line = refused([mode, str(tmp_path / "nothing.csv")])
        assert "nothing.csv" in line


def test_a_directory_is_refused_with_one_line(tmp_path: Path) -> None:
    for mode in ("line", "drift"):
        refused([mode, str(tmp_path)])


def test_an_empty_file_and_a_header_only_file_are_refused(tmp_path: Path) -> None:
    empty = tmp_path / "empty.csv"
    empty.write_bytes(b"")
    header_only = tmp_path / "header.csv"
    header_only.write_text(",".join(HEADER) + "\n", encoding="utf-8")
    for mode in ("line", "drift"):
        assert "empty" in refused([mode, str(empty)]).lower()
        assert "fewer than two rows" in refused([mode, str(header_only)])


def test_a_file_that_is_not_utf8_text_is_refused_not_a_crash(tmp_path: Path) -> None:
    path = tmp_path / "bin.csv"
    path.write_bytes(b"\xff\xfe\x00\x01 not csv \x80\x81\n" * 5)
    for mode in ("line", "drift"):
        refused([mode, str(path)])


@pytest.mark.parametrize("missing", REQUIRED)
@pytest.mark.parametrize("mode", ["line", "drift"])
def test_each_required_column_is_needed_and_named_in_the_refusal(
    tmp_path: Path, missing: str, mode: str
) -> None:
    rows = held_rows(12.0) if mode == "drift" else straight()
    header = [name for name in HEADER if name != missing]
    text = csv_text(rows, header)
    path = tmp_path / "rec.csv"
    path.write_text(text, encoding="utf-8")
    assert missing in refused([mode, str(path)])


@pytest.mark.parametrize("column", REQUIRED)
@pytest.mark.parametrize(
    "cell", ["abc", "", "0x10", "--1", "nan", "NaN", "inf", "-inf", "1e999", "None"]
)
@pytest.mark.parametrize("mode", ["line", "drift"])
def test_a_cell_that_is_not_a_finite_number_is_refused_naming_the_column(
    tmp_path: Path, column: str, cell: str, mode: str
) -> None:
    rows = held_rows(12.0) if mode == "drift" else straight()
    lines = csv_text(rows).splitlines()
    names = lines[0].split(",")
    cells = lines[40].split(",")
    cells[names.index(column)] = cell
    lines[40] = ",".join(cells)
    path = tmp_path / "rec.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert column in refused([mode, str(path)])


def test_a_cell_that_is_not_a_number_in_a_column_the_tool_does_not_read_is_ignored(
    tmp_path: Path,
) -> None:
    """The columns the tool does not read are not its business (the real header has 56)."""
    lines = csv_text(straight()).splitlines()
    names = lines[0].split(",")
    cells = lines[40].split(",")
    cells[names.index("robot_mode")] = "garbage"
    cells[names.index("digital_inputs")] = "zz"
    lines[40] = ",".join(cells)
    path = tmp_path / "rec.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert check(["line", str(path)]).result == "PASS"


def test_a_row_with_too_few_cells_is_refused(tmp_path: Path) -> None:
    lines = csv_text(held_rows(12.0)).splitlines()
    lines[50] = ",".join(lines[50].split(",")[:5])
    path = tmp_path / "rec.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for mode in ("line", "drift"):
        refused([mode, str(path)])


def test_the_recorders_four_decimals_crlf_and_blank_lines_are_read(tmp_path: Path) -> None:
    rows = straight()
    for newline in ("\n", "\r\n"):
        path = tmp_path / "rec.csv"
        path.write_bytes((csv_text(rows, fmt=four_places, newline=newline) + newline).encode())
        assert check(["line", str(path)]).result == "PASS"


def test_columns_may_come_in_any_order_and_among_any_others(tmp_path: Path) -> None:
    header = list(reversed(HEADER))
    path = tmp_path / "rec.csv"
    path.write_text(csv_text(straight(), header), encoding="utf-8")
    assert check(["line", str(path)]).result == "PASS"


def test_a_header_with_only_the_needed_columns_is_enough(tmp_path: Path) -> None:
    path = tmp_path / "rec.csv"
    path.write_text(csv_text(held_rows(12.0), list(REQUIRED)), encoding="utf-8")
    assert check(["drift", str(path)]).result == "PASS"


@pytest.mark.parametrize("count", [0, 1])
def test_fewer_than_two_rows_are_refused(tmp_path: Path, count: int) -> None:
    for mode in ("line", "drift"):
        path = line_file(tmp_path, held_rows(0.0)[:count])
        assert "fewer than two rows" in refused([mode, str(path)])


def test_a_recording_shorter_than_two_rest_windows_is_refused_whatever_it_holds(
    tmp_path: Path,
) -> None:
    """Guard of the tool (the specification does not state it): a `line` recording under 0.4 s.
    With the specification alone the rest rule would already refuse every such recording whose
    move is 20 mm (the two windows would overlap), so this only changes the words."""
    for seconds in (0.0, 0.1, 0.2, 0.399):
        rows = held_rows(seconds)
        if len(rows) < 2:
            rows = held_rows(0.016)
        path = line_file(tmp_path, rows)
        refused(["line", str(path)])
    teleport = held_rows(0.399)
    n = len(teleport)
    rows = [(ms, A if i < n // 2 else B, d, q) for i, (ms, _, d, q) in enumerate(teleport)]
    refused(["line", str(line_file(tmp_path, rows))])


# ---------------------------------------------------------------- 4. refusals of `line`


def test_a_recording_that_starts_while_the_arm_moves_is_refused_with_the_words(
    tmp_path: Path,
) -> None:
    moving = line_rows(A, B, rest_s=0.0, move_s=2.0)
    rows = moving + [(moving[-1][0] + 8 * k, B, 0.0, REST_Q) for k in range(1, 70)]
    line = refused(["line", str(line_file(tmp_path, rows))])
    assert line == (
        "The recording must start before the move and end after it (the arm was moving at its "
        "start)."
    )


def test_a_recording_that_ends_while_the_arm_moves_is_refused_with_the_words(
    tmp_path: Path,
) -> None:
    full = line_rows(A, B, rest_s=0.5, move_s=2.0)
    rows = full[: len(full) - 70]  # cut at the end of the motion, arm still moving
    line = refused(["line", str(line_file(tmp_path, rows))])
    assert line == (
        "The recording must start before the move and end after it (the arm was moving at its end)."
    )


def test_a_move_shorter_than_20_mm_is_refused_with_its_length(tmp_path: Path) -> None:
    for length in (0.0, 5.0, 19.0, 19.9, 19.999):
        rows = line_rows(A, (A[0] + length, A[1], A[2]))
        line = refused(["line", str(line_file(tmp_path, rows))])
        m = re.fullmatch(
            r"The move is shorter than 20 mm \((\d+\.\d+) mm\); nothing can be measured\.", line
        )
        assert m, line
        assert float(m[1]) == pytest.approx(length, abs=0.0011)


def test_a_move_of_exactly_20_mm_is_measured(tmp_path: Path) -> None:
    rows = line_rows(A, (A[0] + 20.0, A[1], A[2]))
    report = check(["line", str(line_file(tmp_path, rows))])
    assert report.result == "PASS"
    assert figures(report.text)[1] == 20.0
    longer = line_rows(A, (A[0] + 20.001, A[1], A[2]))
    assert figures(check(["line", str(line_file(tmp_path, longer))]).text)[1] == 20.001


def test_a_move_that_returns_to_its_start_is_refused_not_passed(tmp_path: Path) -> None:
    """A to C and back to A: the end points coincide, there is no line to measure against."""
    c = (150.0, 230.0, 300.0)
    out = line_rows(A, c, rest_s=0.5, move_s=1.0)
    back = line_rows(c, A, rest_s=0.0, move_s=1.0)
    base = out[-1][0] + 8 - back[0][0]
    rows = out[:-1] + [(ms + base, pos, d, q) for ms, pos, d, q in back]
    rows += [(rows[-1][0] + 8 * k, A, 0.0, REST_Q) for k in range(1, 70)]
    line = refused(["line", str(line_file(tmp_path, rows))])
    assert "shorter than 20 mm" in line


def test_a_constant_recording_is_refused_not_passed(tmp_path: Path) -> None:
    refused(["line", str(line_file(tmp_path, held_rows(5.0, drag=0.0)))])
    refused(["line", str(line_file(tmp_path, held_rows(30.0, drag=0.0)))])


def test_all_zero_columns_are_refused_not_passed(tmp_path: Path) -> None:
    zero = [(0, (0.0, 0.0, 0.0), 0.0, (0.0,) * 6) for _ in range(300)]
    refused(["line", str(line_file(tmp_path, zero))])
    refused(["drift", str(line_file(tmp_path, zero))])
    stamped = [(8 * i, (0.0, 0.0, 0.0), 0.0, (0.0,) * 6) for i in range(300)]
    refused(["line", str(line_file(tmp_path, stamped))])
    refused(["drift", str(line_file(tmp_path, stamped))])  # drag mode was not on


def test_one_row_in_a_rest_window_is_refused_not_passed(tmp_path: Path) -> None:
    """A window of a single row cannot show that the arm was at rest; the rule as written would
    pass it vacuously (a window of one row has no change). Both ends. Since ruling 129(d) such a
    recording always has a gap over 0.1 s, so it is the gap rule that refuses it (see the
    arithmetic test below: the rest window's "fewer than two rows" can no longer be reached)."""
    full = straight()
    head = full[:1] + [(ms + 1000, p, d, q) for ms, p, d, q in full[40:]]
    line = refused(["line", str(line_file(tmp_path, head))])
    assert "has a gap of" in line
    tail = [*full[:-41], (full[-1][0] + 1000, full[-1][1], 0.0, REST_Q)]
    line = refused(["line", str(line_file(tmp_path, tail))])
    assert "has a gap of" in line


def test_rows_one_second_apart_are_refused_not_passed(tmp_path: Path) -> None:
    rows = [(1_000_000 + 1000 * i, A if i < 3 else B, 0.0, REST_Q) for i in range(8)]
    refused(["line", str(line_file(tmp_path, rows))])
    ten = [(1_000_000 + 1000 * i, A if i < 5 else B, 1.0, REST_Q) for i in range(12)]
    refused(["line", str(line_file(tmp_path, ten))])


def test_a_rest_window_that_spans_less_than_0_19_s_is_refused(tmp_path: Path) -> None:
    """Guard of the tool (not in the specification): a window of two or more rows that spans
    under 0.19 s. The recording is straight and at rest at both ends, so the specification's own
    rules would pass it; the tool refuses because 0.15 s of rest was seen, not 0.25 s."""
    full = straight()
    # rows at 0, 48, 96 and 160 ms, then the rows from 256 ms on (no gap over 0.1 s): the first
    # window spans 0.16 s
    start_ms = full[0][0]
    keep = [r for r in full if r[0] - start_ms in (0, 48, 96, 160) or r[0] - start_ms >= 256]
    assert "nothing can be measured" in refused(["line", str(line_file(tmp_path, keep))])
    # 0.192 s (the row 24 steps on) is enough
    ok = [r for r in full if r[0] - start_ms in (0, 48, 96, 144, 192) or r[0] - start_ms >= 256]
    assert check(["line", str(line_file(tmp_path, ok))]).result == "PASS"


# ---------------------------------------------------------------- 5. refusals of `drift`


def test_drag_mode_not_on_in_a_row_is_refused_with_the_words_and_the_file_line(
    tmp_path: Path,
) -> None:
    for value in (0.0, 2.0, -1.0, 0.5):
        rows = with_row(held_rows(12.0), 99, drag=value)  # data row 100 is file line 101
        line = refused(["drift", str(line_file(tmp_path, rows))])
        assert re.fullmatch(
            r"Drag mode was not on for the whole recording \((line|row) 101\)\.", line
        )


def test_drag_mode_off_in_the_first_and_in_the_last_row_is_refused(tmp_path: Path) -> None:
    """The first data row is file line 2; the last of N data rows is file line N + 1."""
    first = with_row(held_rows(12.0), 0, drag=0.0)
    assert named_line(refused(["drift", str(line_file(tmp_path, first))])) == 2
    rows = held_rows(12.0)
    last = with_row(rows, len(rows) - 1, drag=0.0)
    line = refused(["drift", str(line_file(tmp_path, last))])
    assert named_line(line) == len(rows) + 1


def test_drag_mode_off_after_the_tenth_second_is_still_refused(tmp_path: Path) -> None:
    """Every row must have drag_status 1, not only those of the first 10 s."""
    rows = with_row(held_rows(14.0), 1500, drag=0.0)  # at 12 s
    refused(["drift", str(line_file(tmp_path, rows))])


def test_the_first_row_that_is_off_is_the_one_named(tmp_path: Path) -> None:
    rows = with_row(with_row(held_rows(12.0), 300, drag=0.0), 100, drag=0.0)
    assert named_line(refused(["drift", str(line_file(tmp_path, rows))])) == 102


def test_a_drift_recording_with_drag_off_throughout_is_refused_not_measured(tmp_path: Path) -> None:
    refused(["drift", str(line_file(tmp_path, held_rows(12.0, drag=0.0)))])


def test_a_drift_recording_shorter_than_10_s_is_refused_with_its_length(tmp_path: Path) -> None:
    for seconds in (0.016, 5.0, 9.0, 9.9, 9.992):
        rows = held_rows(seconds)
        covered = (rows[-1][0] - rows[0][0]) / 1000.0
        line = refused(["drift", str(line_file(tmp_path, rows))])
        m = re.fullmatch(r"The recording covers (\d+(?:\.\d+)?) s; 10 s are needed\.", line)
        assert m, line
        assert float(m[1]) == pytest.approx(covered, abs=0.0006)


def test_a_drift_recording_of_exactly_10_s_is_measured(tmp_path: Path) -> None:
    rows = held_rows(10.0)
    assert (rows[-1][0] - rows[0][0]) == 10_000
    assert check(["drift", str(line_file(tmp_path, rows))]).result == "PASS"
    short = [(ms, p, d, q) for ms, p, d, q in rows[:-1]]  # 9.992 s
    refused(["drift", str(line_file(tmp_path, short))])


def test_a_drift_recording_of_exactly_10_s_at_a_large_time_stamp_is_measured(
    tmp_path: Path,
) -> None:
    for start in (0, 1_700_000_000_000):
        rows = held_rows(10.0, start_ms=start)
        assert check(["drift", str(line_file(tmp_path, rows))]).result == "PASS"
        short = [(ms, p, d, q) for ms, p, d, q in rows[:-1]]
        refused(["drift", str(line_file(tmp_path, short))])


def test_drag_off_is_reported_before_the_recording_is_too_short(tmp_path: Path) -> None:
    """tools.md 12 steps 1 and 2 of `drift`, in that order."""
    rows = with_row(held_rows(5.0), 20, drag=0.0)
    assert "Drag mode was not on" in refused(["drift", str(line_file(tmp_path, rows))])


def test_a_held_arm_with_drag_on_passes_with_zero_figures(tmp_path: Path) -> None:
    report = check(["drift", str(line_file(tmp_path, held_rows(12.0)))])
    assert report.result == "PASS"
    assert drift_figures(report.text) == (0.0, 0.0, 1)


# ---------------------------------------------------------------- 6. the clock


def test_a_clock_that_goes_back_is_refused_in_both_modes(tmp_path: Path) -> None:
    for mode, rows in (("line", straight()), ("drift", held_rows(12.0))):
        back = with_row(rows, 200, ms=rows[199][0] - 1)
        line = refused([mode, str(line_file(tmp_path, back))])
        assert re.fullmatch(r"The controller's clock went back at (line|row) \d+\.", line), line
        assert named_line(line) == 202  # data row 201 (index 200) is file line 202


def test_a_clock_that_goes_back_is_refused_before_anything_else_is_judged(tmp_path: Path) -> None:
    rows = with_row(held_rows(12.0, drag=0.0), 200, ms=1_000_000)  # also drag off
    assert "clock went back" in refused(["drift", str(line_file(tmp_path, rows))])
    moving = line_rows(A, B, rest_s=0.0, move_s=2.0)
    moving = with_row(moving, 100, ms=moving[0][0] - 5)
    assert "clock went back" in refused(["line", str(line_file(tmp_path, moving))])


def test_a_clock_set_back_by_a_whole_hour_is_refused(tmp_path: Path) -> None:
    rows = straight()
    shifted = [
        (ms - (3_600_000 if i >= 100 else 0), p, d, q) for i, (ms, p, d, q) in enumerate(rows)
    ]
    assert "clock went back" in refused(["line", str(line_file(tmp_path, shifted))])


# ---------------------------------------------------------------- 7. stamps, spacing, options


def test_stamps_starting_at_zero_and_at_1_7e12_ms_give_identical_figures(tmp_path: Path) -> None:
    for build in (lambda s: line_rows(A, B, start_ms=s, bend=bump(0.7)), None):
        if build is None:
            break
        outputs = []
        for start in (0, 1, 1_700_000_000_000, 1_700_000_000_003):
            path = line_file(tmp_path, build(start))
            outputs.append(check(["line", str(path)]).text)
        assert len(set(outputs)) == 1, outputs
    outputs = []
    for start in (0, 1_700_000_000_000, 1_700_000_000_007):
        rows = held_rows(12.0, start_ms=start)
        q = list(REST_Q)
        q[2] += 0.1
        rows = with_row(rows, 900, q=q, tcp=(100.5, 200.0, 300.0))
        outputs.append(check(["drift", str(line_file(tmp_path, rows))]).text)
    assert len(set(outputs)) == 1, outputs


def test_the_exact_window_edges_do_not_depend_on_where_the_stamps_start(tmp_path: Path) -> None:
    """A row exactly 0.25 s after the first is the same row for every start: it is in the window
    (see the interpretation test) and displaced 0.1 mm, so the recording is refused for all."""
    for start in (0, 1_700_000_000_000, 1_699_999_999_993):
        rows = straight(start_ms=start, step_ms=10)
        index = next(i for i, r in enumerate(rows) if r[0] - rows[0][0] == 250)
        x, y, z = rows[index][1]
        rows = with_row(rows, index, tcp=(x + 0.1, y, z))
        assert "moving at its start" in refused(["line", str(line_file(tmp_path, rows))])
        later = next(i for i, r in enumerate(rows) if r[0] - rows[0][0] == 260)
        x, y, z = rows[later][1]
        rows = with_row(rows, index, tcp=(x, y, z))  # restore, then displace the next row
        rows = with_row(rows, later, tcp=(x + 0.1, y, z))
        assert check(["line", str(line_file(tmp_path, rows))]).result == "PASS"


@given(seed=st.integers(0, 2**31), start=st.sampled_from([0, 1_700_000_000_000]))
def test_property_uneven_row_times_and_bursts_of_equal_stamps_agree_with_the_reference(
    seed: int, start: int
) -> None:
    rng = random.Random(seed)
    steps = [rng.choice([0, 1, 4, 8, 8, 8, 9, 16, 24]) for _ in range(40)]
    if sum(steps) == 0:
        steps[0] = 8
    bend = (0.0, rng.uniform(0.0, 2.0), 0.0)
    rows = line_rows(
        A,
        B,
        start_ms=start,
        steps=steps,
        bend=lambda u: tuple(b * math.sin(math.pi * u) for b in bend),  # type: ignore[arg-type,return-value]
    )
    text = csv_text(rows)
    # the recording must satisfy the rest rule for the reference to apply
    if (
        reference_rest_range_mm(text, start=True) > 0.05
        or reference_rest_range_mm(text, start=False) > 0.05
    ):
        return
    ref = reference_line(text)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "rec.csv"
        path.write_bytes(text.encode("utf-8"))
        code, out, err = run_tool(["line", str(path)])
    if code == 1 and len(out.splitlines()) == 1:
        # refused by a window that the uneven steps left too thin: allowed, never a pass
        assert min(reference_window_spans_ms(text)) < 190, out
        return
    assert err == ""
    _, move, deviation, _ = figures(out)
    assert move == pytest.approx(ref.move_mm, abs=0.0011)
    assert deviation == pytest.approx(ref.deviation_mm, abs=0.0011)


def test_equal_time_stamps_are_accepted(tmp_path: Path) -> None:
    rows = held_rows(12.0)
    doubled = [r for r in rows for _ in (0, 1)]  # every stamp twice, as a burst would give
    assert check(["drift", str(line_file(tmp_path, doubled))]).result == "PASS"
    assert "clock went back" not in run_tool(["drift", str(line_file(tmp_path, doubled))])[1]


@pytest.mark.parametrize(
    "args",
    [
        ["line", "--max-mm", "0.09"],
        ["line", "--max-mm", "10.01"],
        ["line", "--max-mm", "0"],
        ["line", "--max-mm", "-1"],
        ["line", "--max-mm", "nan"],
        ["line", "--max-mm", "inf"],
        ["line", "--max-mm", "abc"],
        ["line", "--max-mm"],
        ["line", "--max-deg", "0.2"],
        ["drift", "--max-mm", "0.09"],
        ["drift", "--max-mm", "50.01"],
        ["drift", "--max-mm", "nan"],
        ["drift", "--max-deg", "0.009"],
        ["drift", "--max-deg", "5.01"],
        ["drift", "--max-deg", "-0.1"],
        ["drift", "--max-deg", "inf"],
        ["drift", "--max-deg", "x"],
        ["drift", "--bogus"],
    ],
)
def test_options_out_of_range_exit_2_and_print_no_figures(tmp_path: Path, args: list[str]) -> None:
    rows = held_rows(12.0) if args[0] == "drift" else straight()
    path = line_file(tmp_path, rows)
    code, out, err = run_tool([args[0], str(path), *args[1:]])
    assert code == 2, (out, err)
    assert out == ""
    assert "usage" in err.lower()


@pytest.mark.parametrize("argv", [[], ["sideways"], ["line"], ["drift"], ["--help"]])
def test_a_missing_mode_or_file_is_an_options_error(argv: list[str]) -> None:
    code, out, _ = run_tool(argv)
    assert code in (0, 2)
    if argv == ["--help"]:
        assert code == 0
        assert "line" in out
        assert "drift" in out
    else:
        assert code == 2
        assert out == ""


@pytest.mark.parametrize(
    ("mode", "args"),
    [
        ("line", ["--max-mm", "0.1"]),
        ("line", ["--max-mm", "10"]),
        ("line", ["--max-mm", "10.0"]),
        ("drift", ["--max-mm", "0.1"]),
        ("drift", ["--max-mm", "50"]),
        ("drift", ["--max-deg", "0.01"]),
        ("drift", ["--max-deg", "5"]),
        ("drift", ["--max-mm", "0.1", "--max-deg", "5"]),
    ],
)
def test_the_ends_of_the_option_ranges_are_accepted(
    tmp_path: Path, mode: str, args: list[str]
) -> None:
    rows = held_rows(12.0) if mode == "drift" else straight()
    path = line_file(tmp_path, rows)
    assert check([mode, str(path), *args]).result == "PASS"


def test_the_options_come_before_or_after_the_file(tmp_path: Path) -> None:
    path = line_file(tmp_path, straight())
    assert check(["line", "--max-mm", "2", str(path)]).result == "PASS"


# ---------------------------------------------------------------- 8. output and exit codes


def test_the_limit_in_force_is_shown_and_the_output_is_plain_ascii(tmp_path: Path) -> None:
    path = line_file(tmp_path, with_bump(1.5))
    default = check(["line", str(path)])
    assert default.result == "FAIL"
    wide = check(["line", str(path), "--max-mm", "2"])
    assert wide.result == "PASS"
    assert default.code == 1
    assert wide.code == 0
    drift = check(["drift", str(line_file(tmp_path, held_rows(12.0)))])
    assert drift.code == 0
    assert 3 <= len(drift.lines) <= 6


def test_the_exit_code_always_agrees_with_the_last_line(tmp_path: Path) -> None:
    rng = random.Random(7)
    cases: list[tuple[str, list[Row]]] = []
    for _ in range(12):
        cases.append(("line", with_bump(rng.uniform(0.0, 3.0))))
        shifted = with_row(held_rows(11.0), 600, tcp=(100.0 + rng.uniform(0, 4), 200.0, 300.0))
        cases.append(("drift", shifted))
    cases.append(("line", held_rows(5.0, drag=0.0)))
    cases.append(("drift", held_rows(2.0)))
    cases.append(("drift", held_rows(12.0, drag=0.0)))
    for mode, rows in cases:
        code, out, err = run_tool([mode, str(line_file(tmp_path, rows))])
        assert err == ""
        last = out.splitlines()[-1]
        if last == "Result: PASS":
            assert code == 0, out
        elif last == "Result: FAIL":
            assert code == 1, out
        else:
            assert code == 1, out  # a refusal: one line, no result line
            assert len(out.splitlines()) == 1, out
        assert out.isascii()


def test_the_tool_reads_nothing_but_the_one_file_and_changes_nothing(tmp_path: Path) -> None:
    path = line_file(tmp_path, straight())
    before = path.read_bytes()
    check(["line", str(path)])
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["rec.csv"]


# ---------------------------------------------------------------- 9. wrappers


def test_the_sh_wrapper_calls_the_module_and_passes_arguments_through() -> None:
    path = ROOT / "scripts" / "check_path.sh"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("#!/bin/sh")
    assert "-m backend.tools.check_path" in text
    assert '"$@"' in text
    assert ".venv/bin/python" in text
    assert path.stat().st_mode & 0o111


def test_the_bat_wrapper_calls_the_module_and_passes_arguments_through() -> None:
    path = ROOT / "scripts" / "check_path.bat"
    raw = path.read_bytes()
    assert b"\r\n" in raw
    assert raw.count(b"\n") == raw.count(b"\r\n")
    text = raw.decode("utf-8")
    assert "-m backend.tools.check_path %*" in text
    assert r".venv\Scripts\python.exe" in text
    assert "Run scripts\\setup.bat first." in text
    assert "CR3_NO_PAUSE" in text
    assert "pause" in text
    assert "Exit code" in text


# ---------------------------------------------------------------- 10. interpretations
# Points where the specification is silent and the tool chose. Each test pins what the tool does.


def test_the_row_named_in_a_refusal_is_the_files_line_with_the_header_as_line_1(
    tmp_path: Path,
) -> None:
    """Ruling 119(c): drag mode and the clock name the file's line; data index 6 is line 8."""
    rows = with_row(held_rows(12.0), 6, drag=0.0)
    assert named_line(refused(["drift", str(line_file(tmp_path, rows))])) == 8
    rows = with_row(held_rows(12.0), 6, ms=held_rows(12.0)[5][0] - 1)
    assert named_line(refused(["drift", str(line_file(tmp_path, rows))])) == 8


def test_interpretation_a_bad_cell_names_its_line_of_the_file_with_the_header_as_line_1(
    tmp_path: Path,
) -> None:
    """A different numbering from the one above: the specification asks only for "one line naming
    the problem" for a cell that is not a number."""
    lines = csv_text(held_rows(12.0)).splitlines()
    names = lines[0].split(",")
    cells = lines[7].split(",")  # the 7th data row, file line 8
    cells[names.index("tcp_y_mm")] = "oops"
    lines[7] = ",".join(cells)
    path = tmp_path / "rec.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    line = refused(["drift", str(path)])
    assert "line 8" in line
    assert "tcp_y_mm" in line


def test_interpretation_the_order_of_the_checks_of_line(tmp_path: Path) -> None:
    """file, columns and cells, then fewer than two rows, then the clock, then (tool guards) the
    coverage and the windows' rows, then rest at the start, rest at the end, then the length of
    the move. The specification lists the last three as steps 1 and 2 and does not say whether
    the start or the end is judged first."""
    moving_both = line_rows(A, B, rest_s=0.0, move_s=2.0)
    assert "moving at its start" in refused(["line", str(line_file(tmp_path, moving_both))])
    short_and_still = held_rows(3.0, drag=0.0)
    assert "shorter than 20 mm" in refused(["line", str(line_file(tmp_path, short_and_still))])
    # the rest rule comes before the length: a short move that also starts moving says moving
    short_moving = line_rows(A, (A[0] + 5.0, A[1], A[2]), rest_s=0.0, move_s=2.0)
    assert "moving at its start" in refused(["line", str(line_file(tmp_path, short_moving))])


def test_interpretation_a_rest_window_is_judged_by_the_range_of_each_coordinate(
    tmp_path: Path,
) -> None:
    """Step 1 says "no tcp coordinate changes by more than 0.05 mm" in the window. The tool takes
    the range (largest minus smallest) of each coordinate. Rows at -0.03, 0, +0.03 in x never
    differ from the first row by more than 0.03 but span 0.06: refused. Compare the first row
    only (0.03) and it would pass."""
    rows = straight()
    for i, value in ((3, -0.03), (4, 0.03)):
        rows = with_row(rows, i, tcp=(A[0] + value, A[1], A[2]))
    assert "moving at its start" in refused(["line", str(line_file(tmp_path, rows))])


def test_interpretation_the_first_and_last_0_25_s_include_the_row_exactly_0_25_s_away(
    tmp_path: Path,
) -> None:
    rows = straight(step_ms=10)
    start = rows[0][0]
    at_250 = next(i for i, r in enumerate(rows) if r[0] - start == 250)
    x, y, z = rows[at_250][1]
    moved = with_row(rows, at_250, tcp=(x + 0.1, y, z))
    assert "moving at its start" in refused(["line", str(line_file(tmp_path, moved))])
    after = with_row(rows, at_250 + 1, tcp=(x + 0.1, y, z))
    assert check(["line", str(line_file(tmp_path, after))]).result == "PASS"
    end = rows[-1][0]
    at_end_250 = next(i for i, r in enumerate(rows) if end - r[0] == 250)
    x, y, z = rows[at_end_250][1]
    moved = with_row(rows, at_end_250, tcp=(x, y + 0.1, z))
    assert "moving at its end" in refused(["line", str(line_file(tmp_path, moved))])


def test_interpretation_the_drift_window_is_the_first_10_s_and_includes_the_row_at_10_s(
    tmp_path: Path,
) -> None:
    rows = held_rows(14.0)
    start = rows[0][0]
    at_10 = next(i for i, r in enumerate(rows) if r[0] - start == 10_000)
    inside = with_row(rows, at_10, tcp=(105.0, 200.0, 300.0))
    assert check(["drift", str(line_file(tmp_path, inside))]).result == "FAIL"
    outside = with_row(rows, at_10 + 1, tcp=(105.0, 200.0, 300.0))
    report = check(["drift", str(line_file(tmp_path, outside))])
    assert report.result == "PASS"
    assert drift_figures(report.text)[0] == 0.0


def test_interpretation_drift_is_measured_from_the_first_row_not_from_the_mean(
    tmp_path: Path,
) -> None:
    """The specification says "from its first row". A first row 1.5 mm off an otherwise still
    arm therefore reads as 1.5 mm of drift (an outlier in row 1 counts in full)."""
    rows = with_row(held_rows(12.0), 0, tcp=(101.5, 200.0, 300.0))
    report = check(["drift", str(line_file(tmp_path, rows))])
    assert drift_figures(report.text)[0] == 1.5


def test_interpretation_a_limit_has_1e_9_of_slack(tmp_path: Path) -> None:
    """A figure at the limit plus 5e-10 passes (floating point slack); plus 1e-6 fails."""
    assert check(["line", str(line_file(tmp_path, with_bump(1.0000000005)))]).result == "PASS"
    assert check(["line", str(line_file(tmp_path, with_bump(1.000001)))]).result == "FAIL"


def test_interpretation_drag_status_must_equal_1_exactly(tmp_path: Path) -> None:
    for value in (0.9999999, 1.0000001, 2.0):
        rows = with_row(held_rows(12.0), 10, drag=value)
        assert "Drag mode was not on" in refused(["drift", str(line_file(tmp_path, rows))])
    rows = held_rows(12.0)  # the value 1.0 written as "1.0" and as "1"
    text = csv_text(rows)
    path = tmp_path / "rec.csv"
    path.write_text(text, encoding="utf-8")
    assert check(["drift", str(path)]).result == "PASS"


def test_a_sparse_drift_recording_is_refused_for_its_gap_not_measured(tmp_path: Path) -> None:
    """Ruling 119(a): rows one second apart, and two rows 10 s apart, are refused with the gap
    (the rule that this replaces measured them and passed them)."""
    rows = [(1_000_000 + 1000 * i, (100.0, 200.0, 300.0), 1.0, REST_Q) for i in range(11)]
    assert "gap of 1.000 s" in refused(["drift", str(line_file(tmp_path, rows))])
    two = [rows[0], rows[-1]]
    assert "gap of 10.000 s" in refused(["drift", str(line_file(tmp_path, two))])


def test_interpretation_a_drift_recording_of_zeros_with_drag_on_is_a_pass(tmp_path: Path) -> None:
    """Not stated: a recording that is all zeros apart from drag_status 1 and the clock holds a
    pose of (0, 0, 0) and six zero angles, which no real arm reports. The tool passes it."""
    rows = [(8 * i, (0.0, 0.0, 0.0), 1.0, (0.0,) * 6) for i in range(1300)]
    assert check(["drift", str(line_file(tmp_path, rows))]).result == "PASS"


# ---------------------------------------------------------------- 11. ruling 119 (T6.6b)

GAP_WORDS = re.compile(
    r"the recording has a gap of (\d+\.\d+) s at line (\d+); record again\.", re.IGNORECASE
)


def shifted_from(rows: Sequence[Row], index: int, extra_ms: int) -> list[Row]:
    """`rows` with every row from `index` on later by `extra_ms`: the gap between the rows
    `index - 1` and `index` is the step plus `extra_ms`."""
    return [(ms + (extra_ms if i >= index else 0), p, d, q) for i, (ms, p, d, q) in enumerate(rows)]


def gap_of(message: str) -> tuple[float, int]:
    found = GAP_WORDS.fullmatch(message)
    assert found, message
    return float(found[1]), int(found[2])


# -- item (a): a drift recording with rows more than 0.1 s apart is refused -------------------


@pytest.mark.parametrize("start", [0, 1_000_000, 1_700_000_000_000])
def test_a_10_s_drift_recording_at_8_ms_rows_passes(tmp_path: Path, start: int) -> None:
    rows = held_rows(10.0, start_ms=start)
    assert len(rows) == 1251
    assert check(["drift", str(line_file(tmp_path, rows))]).result == "PASS"
    assert check(["drift", str(line_file(tmp_path, held_rows(12.0, start_ms=start)))]).result == (
        "PASS"
    )


@pytest.mark.parametrize("start", [0, 1_700_000_000_000])
@pytest.mark.parametrize("extra_ms", [93, 96, 142, 392])
@pytest.mark.parametrize("index", [1, 2, 625, 1200])
def test_one_gap_just_over_0_1_s_anywhere_in_the_10_s_is_refused_with_the_gap_and_the_line(
    tmp_path: Path, index: int, extra_ms: int, start: int
) -> None:
    """extra_ms of 93 makes the gap 0.101 s. The line named is the file's line of the row that
    comes after the gap (data row `index` is file line `index` + 2), the way a clock that goes
    back names the row it goes back at (interpretation: the ruling says only "at line {n}")."""
    base = held_rows(30.0, start_ms=start)
    assert base[index][0] - base[0][0] + extra_ms <= 10_000  # the later row is inside the 10 s
    rows = shifted_from(base, index, extra_ms)
    gap_s, line = gap_of(refused(["drift", str(line_file(tmp_path, rows))]))
    assert gap_s == pytest.approx((8 + extra_ms) / 1000.0, abs=0.0006)
    assert line == index + 2


@pytest.mark.parametrize("start", [0, 1_700_000_000_000])
@pytest.mark.parametrize("index", [1, 625, 1200])
def test_a_gap_of_exactly_0_1_s_passes(tmp_path: Path, index: int, start: int) -> None:
    rows = shifted_from(held_rows(12.0, start_ms=start), index, 92)
    assert rows[index][0] - rows[index - 1][0] == 100
    assert check(["drift", str(line_file(tmp_path, rows))]).result == "PASS"


def test_a_gap_just_under_0_1_s_passes(tmp_path: Path) -> None:
    rows = shifted_from(held_rows(12.0), 700, 91)  # 99 ms
    assert check(["drift", str(line_file(tmp_path, rows))]).result == "PASS"


@pytest.mark.parametrize("extra_ms", [92, 200, 5000])
def test_a_gap_after_the_10_s_does_not_matter(tmp_path: Path, extra_ms: int) -> None:
    """Rows from the one at 10.4 s on are late (even by 5 s): the first 10 s are dense, and the
    figures are those of the first 10 s."""
    rows = shifted_from(held_rows(14.0), 1300, extra_ms)
    report = check(["drift", str(line_file(tmp_path, rows))])
    assert report.result == "PASS"
    assert drift_figures(report.text)[0] == 0.0


def test_a_gap_that_starts_at_the_row_exactly_10_s_in_does_not_matter(tmp_path: Path) -> None:
    """The gap from the row at 10.000 s to the next one lies after the first 10 s."""
    rows = held_rows(14.0)
    at_10 = next(i for i, r in enumerate(rows) if r[0] - rows[0][0] == 10_000)
    shifted = shifted_from(rows, at_10 + 1, 500)
    assert check(["drift", str(line_file(tmp_path, shifted))]).result == "PASS"


def test_the_last_gap_inside_the_10_s_is_found(tmp_path: Path) -> None:
    """A recording of exactly 10 s whose last row is 0.104 s after the one before it."""
    rows = held_rows(10.0)
    thinned = rows[:-13] + rows[-1:]
    assert thinned[-1][0] - thinned[-2][0] == 104
    gap_s, line = gap_of(refused(["drift", str(line_file(tmp_path, thinned))]))
    assert gap_s == pytest.approx(0.104, abs=0.0006)
    assert line == len(thinned) + 1


def test_two_rows_10_s_apart_and_eleven_rows_1_s_apart_are_refused_with_the_gap(
    tmp_path: Path,
) -> None:
    eleven = [(1_000_000 + 1000 * i, (100.0, 200.0, 300.0), 1.0, REST_Q) for i in range(11)]
    gap_s, line = gap_of(refused(["drift", str(line_file(tmp_path, eleven))]))
    assert (gap_s, line) == (1.0, 3)
    two = [eleven[0], eleven[-1]]
    gap_s, line = gap_of(refused(["drift", str(line_file(tmp_path, two))]))
    assert (gap_s, line) == (10.0, 3)
    moved = [eleven[0], (eleven[-1][0], (150.0, 200.0, 300.0), 1.0, REST_Q)]
    assert "gap" in refused(["drift", str(line_file(tmp_path, moved))])


@pytest.mark.parametrize("seed", range(6))
def test_uneven_rows_that_never_exceed_0_1_s_pass_and_are_measured(
    tmp_path: Path, seed: int
) -> None:
    rng = random.Random(seed)
    stamps = [1_000_000]
    while stamps[-1] - stamps[0] < 12_000:
        stamps.append(stamps[-1] + rng.choice([0, 0, 1, 8, 16, 50, 99, 100, 100]))
    rows: list[Row] = []
    for ms in stamps:
        shift = 0.0 if ms - stamps[0] < 5000 else 0.5  # a real drift, so the figures say something
        rows.append((ms, (100.0 + shift, 200.0, 300.0), 1.0, REST_Q))
    text = csv_text(rows)
    path = tmp_path / "rec.csv"
    path.write_bytes(text.encode("utf-8"))
    report = check(["drift", str(path)])
    assert report.result == "PASS"
    assert drift_figures(report.text)[0] == pytest.approx(reference_drift(text).move_mm, abs=0.0006)


def test_the_order_of_the_checks_of_drift_is_the_clock_then_drag_mode_then_the_gap(
    tmp_path: Path,
) -> None:
    gap = shifted_from(held_rows(12.0), 300, 500)  # a gap of 0.508 s at data row 300
    assert "gap" in refused(["drift", str(line_file(tmp_path, gap))])
    off = with_row(gap, 900, drag=0.0)  # drag mode off later than the gap: named first
    assert "Drag mode was not on" in refused(["drift", str(line_file(tmp_path, off))])
    back = with_row(off, 1000, ms=off[999][0] - 1)  # the clock later than both: named first
    assert "clock went back" in refused(["drift", str(line_file(tmp_path, back))])
    over_gap = with_row(gap, 1000, ms=gap[999][0] - 1)
    assert "clock went back" in refused(["drift", str(line_file(tmp_path, over_gap))])


# -- item (b): the rest windows are the first and the last 0.25 s -------------------------------


def window_rows(rows: Sequence[Row], offsets_ms: Sequence[int], *, at_start: bool) -> list[Row]:
    """`rows` with every row of the first (or last) 0.25 s replaced by one row at rest at each of
    the given offsets (ms from the first row, or before the last row), the rest unchanged."""
    first, last = rows[0][0], rows[-1][0]
    if at_start:
        kept = [r for r in rows if r[0] - first > 250]
        placed = [(first + o, A, 0.0, REST_Q) for o in sorted(offsets_ms)]
        return placed + kept
    kept = [r for r in rows if last - r[0] > 250]
    placed = [(last - o, B, 0.0, REST_Q) for o in sorted(offsets_ms, reverse=True)]
    return kept + placed


@pytest.mark.parametrize("which", ["start", "end", "both"])
def test_the_rows_at_192_and_200_ms_missing_from_a_good_recording_still_pass(
    tmp_path: Path, which: str
) -> None:
    """The wrong refusal of the 0.2 s window: its rows then spanned 184 ms. With the 0.25 s window
    the rows from 208 to 248 ms remain."""
    rows = straight()
    first, last = rows[0][0], rows[-1][0]
    drop: set[int] = set()
    if which in ("start", "both"):
        drop |= {first + 192, first + 200}
    if which in ("end", "both"):
        drop |= {last - 192, last - 200}
    kept = [r for r in rows if r[0] not in drop]
    assert len(kept) == len(rows) - len(drop)
    report = check(["line", str(line_file(tmp_path, kept))])
    assert report.result == "PASS"
    assert figures(report.text)[1] == 100.0


@pytest.mark.parametrize("at_start", [True, False])
def test_eight_consecutive_rows_missing_inside_a_rest_window_still_pass(
    tmp_path: Path, at_start: bool
) -> None:
    rows = straight()
    first, last = rows[0][0], rows[-1][0]
    for from_ms in (24, 96, 176):
        if at_start:
            gone = {first + from_ms + 8 * k for k in range(8)}
        else:
            gone = {last - from_ms - 8 * k for k in range(8)}
        kept = [r for r in rows if r[0] not in gone]
        assert len(kept) == len(rows) - 8
        assert check(["line", str(line_file(tmp_path, kept))]).result == "PASS", (at_start, from_ms)


def dense(span_ms: int) -> list[int]:
    """Offsets from 0 to `span_ms` with no two more than 50 ms apart (the gap limit is 100)."""
    return [*range(0, span_ms, 50), span_ms]


@pytest.mark.parametrize("at_start", [True, False])
def test_a_window_left_with_one_row_is_refused(tmp_path: Path, at_start: bool) -> None:
    """Ruling 129(d): a window of one row now always sits beside a gap over 0.1 s, and the gap
    rule refuses it (the rest window's own refusal cannot be reached: next test)."""
    rows = window_rows(straight(), [0], at_start=at_start)
    line = refused(["line", str(line_file(tmp_path, rows))])
    assert "has a gap of" in line


@pytest.mark.parametrize("at_start", [True, False])
def test_a_row_just_outside_the_window_does_not_count_as_a_second_row(
    tmp_path: Path, at_start: bool
) -> None:
    """The window ends 0.25 s from the end row: a row at 0.256 s is not in it. Rows at 0, 80 and
    160 ms span 0.16 s; had the row at 256 ms been counted the window would span 0.256 s."""
    rows = window_rows(straight(), [0, 80, 160], at_start=at_start)
    assert "nothing can be measured" in refused(["line", str(line_file(tmp_path, rows))])


@pytest.mark.parametrize("at_start", [True, False])
@pytest.mark.parametrize(
    ("span_ms", "accepted"),
    [(156, False), (160, False), (188, False), (189, False), (190, True), (191, True), (250, True)],
)
def test_a_window_spanning_under_0_19_s_is_refused_and_from_0_19_s_is_measured(
    tmp_path: Path, at_start: bool, span_ms: int, accepted: bool
) -> None:
    """Rows spanning `span_ms` with no gap over 0.1 s anywhere (the next row is at 256 ms): the
    window must span at least 0.19 s. Spans of 150 ms or less cannot occur without a gap over
    0.1 s (see the arithmetic test)."""
    rows = window_rows(straight(), dense(span_ms), at_start=at_start)
    code, out, _ = run_tool(["line", str(line_file(tmp_path, rows))])
    if accepted:
        assert code == 0, out
        assert out.splitlines()[-1] == "Result: PASS"
    else:
        assert code == 1, out
        assert len(out.splitlines()) == 1
        assert "nothing can be measured" in out


@pytest.mark.parametrize("span_ms", [100, 150])
@pytest.mark.parametrize("at_start", [True, False])
def test_a_window_spanning_150_ms_or_less_is_refused_by_the_gap_rule(
    tmp_path: Path, at_start: bool, span_ms: int
) -> None:
    rows = window_rows(straight(), dense(span_ms), at_start=at_start)
    assert "has a gap of" in refused(["line", str(line_file(tmp_path, rows))])


def _window_rows_count_and_span_ms(times_ms_: Sequence[int], *, at_start: bool) -> tuple[int, int]:
    first, last = times_ms_[0], times_ms_[-1]
    inside = [t for t in times_ms_ if (t - first <= 250 if at_start else last - t <= 250)]
    return len(inside), inside[-1] - inside[0]


@given(
    gaps=st.lists(st.integers(min_value=1, max_value=100), min_size=8, max_size=120),
)
def test_arithmetic_with_no_gap_over_0_1_s_a_rest_window_never_has_fewer_than_two_rows(
    gaps: list[int],
) -> None:
    """FINDING (dead rule): rows no more than 100 ms apart that cover at least 0.5 s always leave
    at least two rows, spanning MORE than 150 ms, in each 0.25 s window. So the refusal "too few
    rows in its first or last 0.25 s" can only be reached by a span between 150 and 190 ms; the
    case of fewer than two rows (and of a span of 150 ms or less) is always pre-empted by the gap
    rule. Checked here on the rule's own arithmetic, and through the tool's pure function."""
    t = [0]
    for g in gaps:
        t.append(t[-1] + g)
    if t[-1] < 500:
        return
    spans: list[int] = []
    for at_start in (True, False):
        count, span = _window_rows_count_and_span_ms(t, at_start=at_start)
        assert count >= 2
        assert span > 150
        spans.append(span)
    tcp = [A if ms < t[-1] / 2 else B for ms in t]
    if min(spans) >= 190:
        measure_line([ms / 1000 for ms in t], tcp)  # not refused for its rest windows
    else:
        with pytest.raises(PathRefused, match="too few rows"):
            measure_line([ms / 1000 for ms in t], tcp)


@pytest.mark.parametrize("at_start", [True, False])
def test_a_row_exactly_0_25_s_from_the_end_is_in_the_window(tmp_path: Path, at_start: bool) -> None:
    """The window's end point is included (ruling 119): the window spans 0.25 s and is measured;
    and if the row at 250 ms is 0.1 mm off, the arm moved."""
    rows = window_rows(straight(), dense(250), at_start=at_start)
    assert check(["line", str(line_file(tmp_path, rows))]).result == "PASS"
    edge_ms = rows[0][0] + 250 if at_start else rows[-1][0] - 250
    moved_row = next(i for i, r in enumerate(rows) if r[0] == edge_ms)
    x, y, z = rows[moved_row][1]
    moved = with_row(rows, moved_row, tcp=(x, y + 0.1, z))
    end = "start" if at_start else "end"
    assert f"moving at its {end}" in refused(["line", str(line_file(tmp_path, moved))])


def test_a_row_at_the_edge_of_the_window_moved_by_the_limit_is_at_rest(tmp_path: Path) -> None:
    rows = window_rows(straight(), dense(250), at_start=True)
    index = next(i for i, r in enumerate(rows) if r[0] == rows[0][0] + 250)
    x, y, z = rows[index][1]
    nudged = with_row(rows, index, tcp=(x, y + 0.05, z))
    assert check(["line", str(line_file(tmp_path, nudged))]).result == "PASS"


def test_a_line_recording_shorter_than_two_rest_windows_is_refused_by_its_guard(
    tmp_path: Path,
) -> None:
    """Interpretation (the guard is the tool's, not the ruling's): under 0.5 s the two 0.25 s
    windows would overlap and the recording is refused for that, whatever it holds; at 0.5 s it
    is judged on its rest rule instead."""
    for seconds in (0.4, 0.45, 0.499):
        held = held_rows(seconds)
        half = len(held) // 2
        rows = [(ms, A if i < half else B, d, q) for i, (ms, _, d, q) in enumerate(held)]
        line = refused(["line", str(line_file(tmp_path, rows))])
        assert "0.5" in line, line
        assert "covers" in line, line
    at_half = [*held_rows(0.5)[:-1], (1_000_500, A, 0.0, REST_Q)]
    assert (at_half[-1][0] - at_half[0][0]) == 500
    line = refused(["line", str(line_file(tmp_path, at_half))])
    assert "covers" not in line, line


# -- item (c): every refusal that names a line names the file's line -----------------------------


def numbered_file(
    tmp_path: Path,
    rows: Sequence[Row],
    *,
    blanks_before: dict[int, int] | None = None,
    bad_cell: tuple[int, str, str] | None = None,
) -> tuple[Path, list[int]]:
    """The recording as a file with blank lines placed before the given data rows (`blanks_before`
    maps a data row to how many), a bad cell `(row, column, text)` when asked; returns the path and
    the file line (header = 1) of every data row."""
    lines = csv_text(rows).splitlines()
    header, data = lines[0], lines[1:]
    names = header.split(",")
    if bad_cell is not None:
        row, column, text = bad_cell
        cells = data[row].split(",")
        cells[names.index(column)] = text
        data[row] = ",".join(cells)
    out = [header]
    file_lines: list[int] = []
    for i, text_line in enumerate(data):
        out.extend("" for _ in range((blanks_before or {}).get(i, 0)))
        out.append(text_line)
        file_lines.append(len(out))
    path = tmp_path / "rec.csv"
    path.write_bytes(("\n".join(out) + "\n").encode("utf-8"))
    return path, file_lines


BLANKS = [
    pytest.param(None, id="no-blank-lines"),
    pytest.param({0: 1}, id="a-blank-line-after-the-header"),
    pytest.param({0: 2, 5: 1, 300: 3, 700: 1}, id="blank-lines-here-and-there"),
]


def blanks_for(spec: dict[int, int] | None, count: int) -> dict[int, int] | None:
    """The blank-line map with rows beyond the recording left out, and two before the last row."""
    if spec is None:
        return None
    return {**{k: v for k, v in spec.items() if k < count}, count - 1: 2}


@pytest.mark.parametrize("spec", BLANKS)
@pytest.mark.parametrize("where", ["first", "middle", "last"])
def test_drag_mode_off_names_the_files_line(
    tmp_path: Path, where: str, spec: dict[int, int] | None
) -> None:
    rows = held_rows(12.0)
    index = {"first": 0, "middle": 777, "last": len(rows) - 1}[where]
    off = with_row(rows, index, drag=0.0)
    path, file_lines = numbered_file(tmp_path, off, blanks_before=blanks_for(spec, len(rows)))
    if where == "first" and spec is None:
        assert file_lines[index] == 2
    assert named_line(refused(["drift", str(path)])) == file_lines[index]


@pytest.mark.parametrize("spec", BLANKS)
@pytest.mark.parametrize("where", ["second", "middle", "last"])
@pytest.mark.parametrize("mode", ["line", "drift"])
def test_a_clock_that_goes_back_names_the_files_line(
    tmp_path: Path, mode: str, where: str, spec: dict[int, int] | None
) -> None:
    rows = held_rows(12.0) if mode == "drift" else straight()
    index = {"second": 1, "middle": len(rows) // 2, "last": len(rows) - 1}[where]
    back = with_row(rows, index, ms=rows[index - 1][0] - 1)
    path, file_lines = numbered_file(tmp_path, back, blanks_before=blanks_for(spec, len(rows)))
    line = refused([mode, str(path)])
    assert "clock went back" in line
    assert named_line(line) == file_lines[index]


@pytest.mark.parametrize("spec", BLANKS)
@pytest.mark.parametrize("where", ["first", "middle", "last"])
def test_a_gap_names_the_files_line_of_the_row_after_it(
    tmp_path: Path, where: str, spec: dict[int, int] | None
) -> None:
    rows = held_rows(10.0)
    if where == "last":
        gapped = rows[:-13] + rows[-1:]  # the last row, 0.104 s after the one before it
        index, expected_gap_s = len(gapped) - 1, 0.104
    else:
        index = {"first": 1, "middle": 600}[where]
        gapped = rows[:index] + rows[index + 13 :]  # 0.104 s between rows index - 1 and index
        expected_gap_s = 0.112
    path, file_lines = numbered_file(tmp_path, gapped, blanks_before=blanks_for(spec, len(gapped)))
    gap_s, line = gap_of(refused(["drift", str(path)]))
    assert gap_s == pytest.approx(expected_gap_s, abs=0.0006)
    assert line == file_lines[index]


@pytest.mark.parametrize("spec", BLANKS)
@pytest.mark.parametrize("where", ["first", "middle", "last"])
@pytest.mark.parametrize("mode", ["line", "drift"])
@pytest.mark.parametrize("column", ["tcp_y_mm", "controller_time_ms", "drag_status"])
def test_a_cell_that_is_not_a_number_names_the_files_line(
    tmp_path: Path, mode: str, where: str, column: str, spec: dict[int, int] | None
) -> None:
    rows = held_rows(12.0) if mode == "drift" else straight()
    index = {"first": 0, "middle": 321, "last": len(rows) - 1}[where]
    path, file_lines = numbered_file(
        tmp_path,
        rows,
        blanks_before=blanks_for(spec, len(rows)),
        bad_cell=(index, column, "oops"),
    )
    line = refused([mode, str(path)])
    assert column in line
    assert named_line(line) == file_lines[index]
    if spec is None and where == "first":
        assert file_lines[index] == 2


def test_a_row_with_too_few_cells_names_the_files_line_when_it_names_one(tmp_path: Path) -> None:
    lines = csv_text(held_rows(12.0)).splitlines()
    lines[50] = ",".join(lines[50].split(",")[:5])  # data row 50 is file line 51
    path = tmp_path / "rec.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for mode in ("line", "drift"):
        line = refused([mode, str(path)])
        if re.search(r"\b(line|row) \d+\b", line):
            assert named_line(line) == 51


def test_times_ms_helper_makes_what_it_says() -> None:
    assert times_ms(4, 8, 5, [0, 1]) == [5, 13, 22, 30]


# ---------------------------------------------------------------- 12. ruling 129(d) (T6.22)
# `line` refuses two consecutive rows more than 0.1 s apart, anywhere; a row with another number
# of cells than the header is refused with its line; the file is read as utf-8-sig.


def two_rests(gap_ms: float, *, rows_each: int = 40, step_ms: int = 8) -> list[Row]:
    """The reviewer's recording: `rows_each` rows at rest at A, a gap of `gap_ms` between the last
    of them and the first of the rows at rest at B (100 mm away), `rows_each` rows at B."""
    start = 1_000_000
    first = [(start + step_ms * i, A, 0.0, REST_Q) for i in range(rows_each)]
    resume = first[-1][0] + gap_ms
    second = [(resume + step_ms * i, B, 0.0, REST_Q) for i in range(rows_each)]
    return first + second


def test_the_reviewers_recording_is_refused_with_the_gap_and_the_files_line(
    tmp_path: Path,
) -> None:
    """R4B-M3: 40 rows at rest at A, a gap of 4.7 s, 40 rows at rest 100 mm away passed with a
    deviation of 0.000 mm. The gap is measured between rows 40 and 41 (file lines 41 and 42)."""
    rows = two_rests(4700)
    code, out, err = run_tool(["line", str(line_file(tmp_path, rows))])
    assert (code, err) == (1, "")
    assert out.count("\n") == 1
    assert "Result:" not in out
    gap_s, line = gap_of(out.strip())
    assert gap_s == pytest.approx(4.7)
    assert line == 42  # the header is line 1: row 41 is on line 42


@pytest.mark.parametrize(
    ("gap_ms", "is_refused"),
    [(100, False), (99.999, False), (100.0004, False), (100.001, True), (101, True), (250, True)],
)
def test_a_gap_exactly_at_the_limit_passes_and_just_over_it_is_refused(
    tmp_path: Path, gap_ms: float, is_refused: bool
) -> None:
    """The limit is 0.1 s, compared in whole microseconds (a figure within half a microsecond of
    the limit is the limit, far inside the 1e-9 s of slack of ruling 119): 100 ms and 100.0004 ms
    are measured, 100.001 ms (one microsecond over) is refused. 40 rows at 8 ms span 0.312 s, so
    each rest window has rows."""
    path = line_file(tmp_path, two_rests(gap_ms))
    if is_refused:
        gap_s, line = gap_of(refused(["line", str(path)]))
        assert gap_s == pytest.approx(gap_ms / 1000, abs=2e-6)
        assert line == 42
    else:
        report = check(["line", str(path)])
        assert report.result == "PASS"
        assert figures(report.text)[1] == 100.0


@pytest.mark.parametrize(
    "where", ["very-start", "in-start-window", "in-the-move", "in-end-window", "very-end"]
)
def test_one_gap_over_the_limit_is_refused_wherever_it_is_and_names_the_row_after_it(
    tmp_path: Path, where: str
) -> None:
    base = straight()  # 8 ms rows: rest 0.5 s, move 2 s, rest 0.5 s
    index = {
        "very-start": 1,
        "in-start-window": 10,
        "in-the-move": 120,
        "in-end-window": len(base) - 10,
        "very-end": len(base) - 1,
    }[where]
    over = shifted_from(base, index, 93)  # 8 + 93 = 101 ms between rows index - 1 and index
    gap_s, line = gap_of(refused(["line", str(line_file(tmp_path, over))]))
    assert gap_s == pytest.approx(0.101, abs=1e-6)
    assert line == index + 2
    at_limit = shifted_from(base, index, 92)  # 100 ms exactly
    assert check(["line", str(line_file(tmp_path, at_limit))]).result == "PASS"


def test_a_gap_is_named_by_its_file_line_with_blank_lines_before_it(tmp_path: Path) -> None:
    rows = two_rests(4700)
    path, file_lines = numbered_file(tmp_path, rows, blanks_before={0: 2, 10: 1, 40: 3})
    assert gap_of(refused(["line", str(path)]))[1] == file_lines[40]


def test_drift_is_unchanged_a_gap_after_the_tenth_second_is_not_a_refusal(
    tmp_path: Path,
) -> None:
    """`drift` keeps its own window: a gap beyond its first 10 s does not matter, one inside it
    does; the same gap anywhere in a `line` recording is refused."""
    held = held_rows(10.0)
    rows = [*held, (held[-1][0] + 4700, (100.0, 200.0, 300.0), 1.0, REST_Q)]
    assert check(["drift", str(line_file(tmp_path, rows))]).result == "PASS"
    inside = held[:600] + held[700:]
    assert "has a gap of" in refused(["drift", str(line_file(tmp_path, inside))])


# -- rows with another number of cells than the header ----------------------------------------


def _edited_file(tmp_path: Path, rows: Sequence[Row], edit: Callable[[list[str]], None]) -> Path:
    lines = csv_text(rows).splitlines()
    edit(lines)
    path = tmp_path / "rec.csv"
    path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    return path


@pytest.mark.parametrize("mode", ["line", "drift"])
@pytest.mark.parametrize("cells", [1, 5, -1])
def test_a_row_with_fewer_cells_than_the_header_is_refused_naming_its_line(
    tmp_path: Path, mode: str, cells: int
) -> None:
    rows = held_rows(12.0) if mode == "drift" else straight()

    def edit(lines: list[str]) -> None:
        parts = lines[51].split(",")  # data row 50: file line 52
        lines[51] = ",".join(parts[: cells if cells >= 0 else len(parts) - 1])

    line = refused([mode, str(_edited_file(tmp_path, rows, edit))])
    assert named_line(line) == 52
    assert "cells" in line


@pytest.mark.parametrize("mode", ["line", "drift"])
@pytest.mark.parametrize("extra", [",", ",1", ",1,2,3"])
def test_a_row_with_more_cells_than_the_header_is_refused_naming_its_line(
    tmp_path: Path, mode: str, extra: str
) -> None:
    rows = held_rows(12.0) if mode == "drift" else straight()

    def edit(lines: list[str]) -> None:
        lines[8] += extra  # file line 9

    line = refused([mode, str(_edited_file(tmp_path, rows, edit))])
    assert named_line(line) == 9
    assert "cells" in line


@pytest.mark.parametrize("mode", ["line", "drift"])
@pytest.mark.parametrize("keep", [1, 4, 9])
def test_a_last_line_cut_in_the_middle_of_a_number_is_refused_naming_its_line(
    tmp_path: Path, mode: str, keep: int
) -> None:
    """A recording whose writer was killed: the last line stops inside a cell. `keep` characters
    of it remain (no newline at the end of the file)."""
    rows = held_rows(12.0) if mode == "drift" else straight()
    lines = csv_text(rows).splitlines()
    last_line = len(lines)
    lines[-1] = lines[-1][:keep]
    path = tmp_path / "rec.csv"
    path.write_bytes("\n".join(lines).encode("utf-8"))  # no final newline
    assert named_line(refused([mode, str(path)])) == last_line


def test_a_blank_line_is_still_skipped_and_the_figures_are_the_same(tmp_path: Path) -> None:
    rows = straight()
    plain = check(["line", str(line_file(tmp_path, rows))]).text
    path, _ = numbered_file(tmp_path, rows, blanks_before={0: 1, 7: 2, 300: 1, len(rows) - 1: 3})
    assert check(["line", str(path)]).text == plain


@pytest.mark.parametrize("mode", ["line", "drift"])
def test_a_file_with_a_utf8_byte_order_mark_is_measured_as_without(
    tmp_path: Path, mode: str
) -> None:
    rows = held_rows(12.0) if mode == "drift" else straight()
    plain = tmp_path / "plain.csv"
    plain.write_bytes(csv_text(rows).encode("utf-8"))
    marked = tmp_path / "marked.csv"
    marked.write_bytes(b"\xef\xbb\xbf" + csv_text(rows).encode("utf-8"))
    expected = check([mode, str(plain)])
    got = check([mode, str(marked)])
    assert (got.code, got.text) == (expected.code, expected.text)
    assert got.result == "PASS"


def test_a_byte_order_mark_does_not_move_the_line_numbers(tmp_path: Path) -> None:
    marked = tmp_path / "marked.csv"
    marked.write_bytes(b"\xef\xbb\xbf" + csv_text(two_rests(4700)).encode("utf-8"))
    assert gap_of(refused(["line", str(marked)]))[1] == 42


def test_the_exit_codes_of_the_new_refusals_and_of_the_options(tmp_path: Path) -> None:
    """tools.md 12: exit 0 on PASS, 1 on FAIL or a refused file, 2 for invalid options."""
    assert run_tool(["line", str(line_file(tmp_path, straight()))])[0] == 0
    assert run_tool(["line", str(line_file(tmp_path, two_rests(4700)))])[0] == 1
    assert run_tool(["line", str(line_file(tmp_path, with_bump(5.0)))])[0] == 1  # a FAIL
    assert run_tool(["line", str(line_file(tmp_path, straight())), "--max-mm", "0"])[0] == 2
