"""Check a path recorded at the robot: ``python -m backend.tools.check_path``.

Specified in ``docs/architecture/tools.md`` section 12 and ``gripper.md`` 11.5 (BOARD.md rulings
106, 107 and 109). The tool reads one CSV file made with the Record panel and nothing else: no
robot, no server, no lock. The ``tcp_*`` columns are the controller's own pose of the active tool
frame, so the tool measures the path as the controller reports it; it is not an independent
measurement of the tool in space.
"""

import argparse
import csv
import itertools
import math
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from backend.tools._common import (
    EXIT_FAILED,
    EXIT_OK,
    Runner,
    check_python,
    guard,
    say,
)

__all__ = [
    "DriftFigures",
    "LineFigures",
    "PathRefused",
    "drift_passes",
    "line_passes",
    "main",
    "measure_drift",
    "measure_line",
]

JOINTS: Final = 6
REST_WINDOW_S: Final = 0.25  # the start and the end of a line recording must be at rest this long
REST_WINDOW_MIN_S: Final = 0.19  # a rest window whose rows span less is not a rest check
REST_MAX_CHANGE_MM: Final = 0.05  # no coordinate changes by more than this in a rest window
MIN_MOVE_MM: Final = 20.0  # a shorter move is refused
LINE_MAX_MM_DEFAULT: Final = 1.0  # PLAN.md section 6
LINE_MAX_MM_RANGE: Final = (0.1, 10.0)
DRIFT_WINDOW_S: Final = 10.0  # the recording must cover this much; the figures are taken over it
DRIFT_MAX_MM_DEFAULT: Final = 2.0  # gripper.md 11.5 (provisional)
DRIFT_MAX_MM_RANGE: Final = (0.1, 50.0)
DRIFT_MAX_DEG_DEFAULT: Final = 0.2  # gripper.md 11.5 (provisional)
DRIFT_MAX_DEG_RANGE: Final = (0.01, 5.0)
DRIFT_MAX_GAP_S: Final = 0.1  # two rows of a drift recording further apart are refused
DRAG_ON: Final = 1.0  # the value of drag_status while drag mode is on
_LIMIT_SLACK: Final = 1e-9  # float slack when comparing a figure with its limit
_US_PER_S: Final = 1_000_000
_MS_PER_S: Final = 1000.0
_REST_WINDOW_US: Final = round(REST_WINDOW_S * _US_PER_S)
_REST_WINDOW_MIN_US: Final = round(REST_WINDOW_MIN_S * _US_PER_S)
_DRIFT_WINDOW_US: Final = round(DRIFT_WINDOW_S * _US_PER_S)
_DRIFT_MAX_GAP_US: Final = round(DRIFT_MAX_GAP_S * _US_PER_S)

_COLUMNS: Final = (
    "controller_time_ms",
    "tcp_x_mm",
    "tcp_y_mm",
    "tcp_z_mm",
    "drag_status",
    *(f"q_actual_deg_j{j}" for j in range(1, JOINTS + 1)),
)

type Point = tuple[float, float, float]


class PathRefused(Exception):
    """A recording in which nothing can be judged, or that is not the kind the check needs. The
    message is the one plain line shown to the operator."""


@dataclass(frozen=True, slots=True)
class LineFigures:
    """The figures of a ``line`` recording (tools.md 12)."""

    rows: int
    move_mm: float
    largest_deviation_mm: float
    at_percent: float  # where the largest deviation is, from start (0) to end (100)


@dataclass(frozen=True, slots=True)
class DriftFigures:
    """The figures of a ``drift`` recording over its first 10 s (tools.md 12)."""

    rows: int  # rows in the window the figures are taken over
    covered_s: float  # what the whole recording covers by the controller's clock
    largest_move_mm: float
    largest_joint_change_deg: float
    joint: int  # 1 to 6: the joint with the largest change


def _micro(later_s: float, earlier_s: float) -> int:
    """A difference of two stamps in whole microseconds (rounded, so that it does not depend on
    where the stamps start)."""
    return round((later_s - earlier_s) * _US_PER_S)


def _file_lines(count: int, line_numbers: Sequence[int] | None) -> Sequence[int]:
    """The file's line of each row: the header is line 1, so the first row is on line 2."""
    return line_numbers if line_numbers is not None else range(2, count + 2)


def _check_clock(controller_time_s: Sequence[float], lines: Sequence[int]) -> None:
    for i, (a, b) in enumerate(itertools.pairwise(controller_time_s), start=1):
        if _micro(b, a) < 0:
            raise PathRefused(f"The controller's clock went back at line {lines[i]}.")


def _check_gaps(
    controller_time_s: Sequence[float], lines: Sequence[int], *, whole: bool = False
) -> None:
    """Refuse two consecutive rows more than the gap limit apart: within the drift window
    (``whole`` False) or anywhere in the recording (``whole`` True, for ``line``)."""
    for i, (a, b) in enumerate(itertools.pairwise(controller_time_s), start=1):
        if not whole and _micro(b, controller_time_s[0]) > _DRIFT_WINDOW_US:
            break
        gap_us = _micro(b, a)
        if gap_us > _DRIFT_MAX_GAP_US:
            raise PathRefused(
                f"The recording has a gap of {gap_us / _US_PER_S:.3f} s at line {lines[i]}; "
                "record again."
            )


def _rest_change_mm(points: Sequence[Point]) -> float:
    """The largest change of any coordinate within ``points`` (its range)."""
    return max(max(p[k] for p in points) - min(p[k] for p in points) for k in range(3))


def _mean_point(points: Sequence[Point]) -> Point:
    n = len(points)
    return (
        math.fsum(p[0] for p in points) / n,
        math.fsum(p[1] for p in points) / n,
        math.fsum(p[2] for p in points) / n,
    )


def _rest_window(
    controller_time_s: Sequence[float], tcp_mm: Sequence[Point], *, at_start: bool
) -> list[Point]:
    first_s = controller_time_s[0]
    last_s = controller_time_s[-1]
    if at_start:
        rows = [i for i, t in enumerate(controller_time_s) if _micro(t, first_s) <= _REST_WINDOW_US]
    else:
        rows = [i for i, t in enumerate(controller_time_s) if _micro(last_s, t) <= _REST_WINDOW_US]
    span_us = _micro(controller_time_s[rows[-1]], controller_time_s[rows[0]])
    if len(rows) < 2 or span_us < _REST_WINDOW_MIN_US:
        where = "start" if at_start else "end"
        raise PathRefused(
            f"The recording has too few rows in its first or last {REST_WINDOW_S} s to see "
            f"whether the arm was at rest at its {where}: nothing can be measured."
        )
    return [tcp_mm[i] for i in rows]


def measure_line(
    controller_time_s: Sequence[float],
    tcp_mm: Sequence[Point],
    line_numbers: Sequence[int] | None = None,
) -> LineFigures:
    """The figures of a ``line`` recording; raises ``PathRefused`` when nothing can be measured.
    ``tcp_mm[i]`` is the tool position of row ``i``; ``line_numbers[i]`` its line in the file
    (default: the header is line 1, so row 0 is line 2). Pure: no I/O."""
    if len(controller_time_s) < 2:
        raise PathRefused("The recording has fewer than two rows. Record for longer.")
    _check_clock(controller_time_s, _file_lines(len(controller_time_s), line_numbers))
    covered_us = _micro(controller_time_s[-1], controller_time_s[0])
    if covered_us < 2 * _REST_WINDOW_US:
        raise PathRefused(
            f"The recording covers {covered_us / _US_PER_S:.3f} s; at least "
            f"{2 * REST_WINDOW_S:.1f} s are needed (rest at the start, the move, rest at the "
            "end): nothing can be measured."
        )
    _check_gaps(controller_time_s, _file_lines(len(controller_time_s), line_numbers), whole=True)
    first = _rest_window(controller_time_s, tcp_mm, at_start=True)
    last = _rest_window(controller_time_s, tcp_mm, at_start=False)
    for where, window in (("start", first), ("end", last)):
        if _rest_change_mm(window) > REST_MAX_CHANGE_MM + _LIMIT_SLACK:
            raise PathRefused(
                "The recording must start before the move and end after it "
                f"(the arm was moving at its {where})."
            )
    start = _mean_point(first)
    end = _mean_point(last)
    direction = (end[0] - start[0], end[1] - start[1], end[2] - start[2])
    move_mm = math.hypot(*direction)
    if move_mm + _LIMIT_SLACK < MIN_MOVE_MM:
        raise PathRefused(
            f"The move is shorter than {MIN_MOVE_MM:.0f} mm ({move_mm:.3f} mm); "
            "nothing can be measured."
        )
    length_squared = move_mm * move_mm
    largest = -1.0
    at_u = 0.0
    for p in tcp_mm:
        u = sum((p[k] - start[k]) * direction[k] for k in range(3)) / length_squared
        u = min(1.0, max(0.0, u))
        foot = (
            start[0] + u * direction[0],
            start[1] + u * direction[1],
            start[2] + u * direction[2],
        )
        deviation = math.dist(p, foot)
        if deviation > largest:
            largest = deviation
            at_u = u
    return LineFigures(
        rows=len(controller_time_s),
        move_mm=move_mm,
        largest_deviation_mm=largest,
        at_percent=at_u * 100.0,
    )


def line_passes(figures: LineFigures, max_mm: float = LINE_MAX_MM_DEFAULT) -> bool:
    """Whether the path was straight enough."""
    return figures.largest_deviation_mm <= max_mm + _LIMIT_SLACK


def measure_drift(
    controller_time_s: Sequence[float],
    tcp_mm: Sequence[Point],
    q_deg: Sequence[Sequence[float]],
    drag_status: Sequence[float],
    line_numbers: Sequence[int] | None = None,
) -> DriftFigures:
    """The figures of a ``drift`` recording; raises ``PathRefused`` when drag mode was not on in
    every row or the recording is shorter than 10 s. ``q_deg[j][i]`` is joint ``j`` (0 to 5) in
    row ``i``; ``line_numbers[i]`` is row ``i``'s line in the file (default: row 0 is line 2).
    Pure: no I/O."""
    if len(controller_time_s) < 2:
        raise PathRefused("The recording has fewer than two rows. Record for longer.")
    lines = _file_lines(len(controller_time_s), line_numbers)
    _check_clock(controller_time_s, lines)
    for i, status in enumerate(drag_status):
        if status != DRAG_ON:
            raise PathRefused(f"Drag mode was not on for the whole recording (line {lines[i]}).")
    covered_us = _micro(controller_time_s[-1], controller_time_s[0])
    if covered_us < _DRIFT_WINDOW_US:
        raise PathRefused(
            f"The recording covers {covered_us / _US_PER_S:.3f} s; "
            f"{DRIFT_WINDOW_S:.0f} s are needed."
        )
    _check_gaps(controller_time_s, lines)
    rows = [
        i
        for i, t in enumerate(controller_time_s)
        if _micro(t, controller_time_s[0]) <= _DRIFT_WINDOW_US
    ]
    largest_mm = max(math.dist(tcp_mm[i], tcp_mm[0]) for i in rows)
    changes = [max(abs(q_deg[j][i] - q_deg[j][0]) for i in rows) for j in range(JOINTS)]
    worst = max(range(JOINTS), key=lambda j: (changes[j], -j))
    return DriftFigures(
        rows=len(rows),
        covered_s=covered_us / _US_PER_S,
        largest_move_mm=largest_mm,
        largest_joint_change_deg=changes[worst],
        joint=worst + 1,
    )


def drift_passes(
    figures: DriftFigures,
    max_mm: float = DRIFT_MAX_MM_DEFAULT,
    max_deg: float = DRIFT_MAX_DEG_DEFAULT,
) -> bool:
    """Whether the arm held still enough."""
    return (
        figures.largest_move_mm <= max_mm + _LIMIT_SLACK
        and figures.largest_joint_change_deg <= max_deg + _LIMIT_SLACK
    )


def _limit(low: float, high: float) -> Callable[[str], float]:
    def parse(text: str) -> float:
        try:
            value = float(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
        if not math.isfinite(value) or not low <= value <= high:
            raise argparse.ArgumentTypeError(f"must be from {low:g} to {high:g}")
        return value

    return parse


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="check_path",
        description="Judge a path recorded at the robot, as the controller reported it.",
    )
    modes = parser.add_subparsers(dest="mode", required=True)
    line = modes.add_parser("line", help="one linear move, from rest to rest: how straight")
    line.add_argument("recording", type=Path, help="CSV file made with the Record panel")
    line.add_argument(
        "--max-mm",
        type=_limit(*LINE_MAX_MM_RANGE),
        default=LINE_MAX_MM_DEFAULT,
        metavar="X",
        help=f"largest deviation allowed, {LINE_MAX_MM_RANGE[0]:g} to {LINE_MAX_MM_RANGE[1]:g} "
        f"(default {LINE_MAX_MM_DEFAULT:g})",
    )
    drift = modes.add_parser("drift", help="drag mode on, hands off: how far the arm drifted")
    drift.add_argument("recording", type=Path, help="CSV file made with the Record panel")
    drift.add_argument(
        "--max-mm",
        type=_limit(*DRIFT_MAX_MM_RANGE),
        default=DRIFT_MAX_MM_DEFAULT,
        metavar="X",
        help=f"largest tool movement allowed, {DRIFT_MAX_MM_RANGE[0]:g} to "
        f"{DRIFT_MAX_MM_RANGE[1]:g} (default {DRIFT_MAX_MM_DEFAULT:g})",
    )
    drift.add_argument(
        "--max-deg",
        type=_limit(*DRIFT_MAX_DEG_RANGE),
        default=DRIFT_MAX_DEG_DEFAULT,
        metavar="X",
        help=f"largest joint change allowed, {DRIFT_MAX_DEG_RANGE[0]:g} to "
        f"{DRIFT_MAX_DEG_RANGE[1]:g} (default {DRIFT_MAX_DEG_DEFAULT:g})",
    )
    return parser


@dataclass(frozen=True, slots=True)
class _Recording:
    controller_time_s: list[float]
    tcp_mm: list[Point]
    drag_status: list[float]
    q_deg: list[list[float]]
    line_numbers: list[int]


def _read(path: Path) -> _Recording:
    try:
        with path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            header = next(reader, None)
            if header is None:
                raise PathRefused(f"{path.name} is empty.")
            index = {name: n for n, name in enumerate(header)}
            missing = [name for name in _COLUMNS if name not in index]
            if missing:
                raise PathRefused(
                    f"{path.name} has no column {missing[0]}. "
                    "Use a file made with the Record panel."
                )
            rows: list[list[float]] = []
            line_numbers: list[int] = []
            for line_number, cells in enumerate(reader, start=2):
                if not cells:
                    continue
                if len(cells) != len(header):
                    raise PathRefused(
                        f"{path.name} line {line_number}: the row has {len(cells)} cells, "
                        f"the header has {len(header)}."
                    )
                values: list[float] = []
                for name in _COLUMNS:
                    n = index[name]
                    try:
                        value = float(cells[n])
                    except IndexError, ValueError:
                        shown = cells[n] if n < len(cells) else ""
                        raise PathRefused(
                            f"{path.name} line {line_number}: {name} is {shown!r}, not a number."
                        ) from None
                    if not math.isfinite(value):
                        raise PathRefused(f"{path.name} line {line_number}: {name} is not finite.")
                    values.append(value)
                rows.append(values)
                line_numbers.append(line_number)
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        raise PathRefused(f"{path} cannot be read: {reason}.") from None
    if len(rows) < 2:
        raise PathRefused(f"{path.name} has fewer than two rows. Record for longer.")
    column = {name: n for n, name in enumerate(_COLUMNS)}
    return _Recording(
        controller_time_s=[row[0] / _MS_PER_S for row in rows],
        tcp_mm=[
            (row[column["tcp_x_mm"]], row[column["tcp_y_mm"]], row[column["tcp_z_mm"]])
            for row in rows
        ],
        drag_status=[row[column["drag_status"]] for row in rows],
        q_deg=[[row[column[f"q_actual_deg_j{j}"]] for row in rows] for j in range(1, JOINTS + 1)],
        line_numbers=line_numbers,
    )


def _check_path(argv: Sequence[str] | None) -> int:
    wrong = check_python()
    if wrong is not None:
        return wrong
    options = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    try:
        recording = _read(options.recording)
        if options.mode == "line":
            line = measure_line(
                recording.controller_time_s, recording.tcp_mm, recording.line_numbers
            )
            passed = line_passes(line, options.max_mm)
            say(f"{line.rows} rows, the move is {line.move_mm:.3f} mm long.")
            say(
                f"Largest deviation from the straight line: {line.largest_deviation_mm:.3f} mm "
                f"at {line.at_percent:.0f} % of the way (limit {options.max_mm:g} mm)."
            )
        else:
            drift = measure_drift(
                recording.controller_time_s,
                recording.tcp_mm,
                recording.q_deg,
                recording.drag_status,
                recording.line_numbers,
            )
            passed = drift_passes(drift, options.max_mm, options.max_deg)
            say(
                f"{drift.rows} rows in the first {DRIFT_WINDOW_S:.0f} s "
                f"({drift.covered_s:.3f} s recorded, by the controller's clock)."
            )
            say(
                f"Tool position moved up to {drift.largest_move_mm:.3f} mm "
                f"(limit {options.max_mm:g} mm)."
            )
            say(
                f"Joint angle changed up to {drift.largest_joint_change_deg:.4f} deg, "
                f"joint {drift.joint} (limit {options.max_deg:g} deg)."
            )
    except PathRefused as refusal:
        say(str(refusal))
        return EXIT_FAILED
    say(f"Result: {'PASS' if passed else 'FAIL'}")
    return EXIT_OK if passed else EXIT_FAILED


def main(argv: Sequence[str] | None = None, *, run: Runner | None = None) -> int:
    """Run the tool and return its exit code (``tools.md`` 1 and 12). ``run`` is unused: this
    tool starts no other program."""
    del run
    return guard("check_path", lambda: _check_path(argv))


if __name__ == "__main__":
    raise SystemExit(main())
