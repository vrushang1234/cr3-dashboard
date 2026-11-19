"""Check the reported joint speeds of a recording: ``python -m backend.tools.check_speeds``.

Specified in ``docs/architecture/tools.md`` section 11 (BOARD.md rulings 72, 107 and 109). The tool
reads one CSV file made with the Record panel and nothing else: no robot, no server, no lock.
"""

import argparse
import csv
import itertools
import math
import statistics
import sys
from collections.abc import Sequence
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

__all__ = ["JointFigures", "main", "measure"]

JOINTS: Final = 6
STILL_LIMIT_DEG_S: Final = 0.25  # the rest rule: 0.05 deg in 200 ms
MOVING_MIN_RATE_DEG_S: Final = 0.3  # a window at or above this rate counts as movement
DIFFERENCE_BASE_DEG_S: Final = 0.25  # largest difference allowed: this plus the fraction below
DIFFERENCE_FRACTION: Final = 0.10  # ... of the joint's "measured up to"
RATIO_MIN: Final = 0.8
RATIO_MAX: Final = 1.25
WINDOW_S: Final = 0.2
WINDOW_MIN_S: Final = 0.19
MIN_RECORDING_S: Final = 1.0  # a shorter recording is refused
SHIFT_MIN_ROWS: Final = -25  # the shift search runs from here ...
SHIFT_MAX_ROWS: Final = 50  # ... to here, in whole rows
DELAY_LIMIT_MS: Final = 200.0  # the length of the rest rule's own window
_MS_PER_S: Final = 1000.0
_DELAY_EPSILON_MS: Final = 1e-6  # float slack when comparing a delay with its limit

_COLUMNS: Final = (
    "controller_time_ms",
    "host_time_s",
    *(f"q_actual_deg_j{j}" for j in range(1, JOINTS + 1)),
    *(f"qd_actual_deg_s_j{j}" for j in range(1, JOINTS + 1)),
)


@dataclass(frozen=True, slots=True)
class JointFigures:
    """The figures of one joint over all windows of a recording (tools.md 11)."""

    reported_up_to_deg_s: float
    measured_up_to_deg_s: float
    largest_difference_deg_s: float
    typical_ratio: float | None  # None when the joint did not move
    opposite_windows: int
    moved: bool
    delay_ms: float | None  # shift times the median row interval; None when it did not move
    shift_rows: int | None  # the best shift; positive when the reported speed trails


def _window_starts(controller_time_s: Sequence[float]) -> tuple[list[int], list[int]]:
    """For every row, the first row of its window (-1 where it has none) and its stretch number
    (the count of backward steps of the controller's clock before it)."""
    count = len(controller_time_s)
    starts = [-1] * count
    stretch = [0] * count
    first = 0  # the first row of the current stretch
    start = 0
    number = 0
    for i in range(count):
        if i > 0 and controller_time_s[i] < controller_time_s[i - 1]:
            first = i
            number += 1
        stretch[i] = number
        start = max(start, first)
        while controller_time_s[i] - controller_time_s[start] > WINDOW_S:
            start += 1
        if controller_time_s[i] - controller_time_s[start] >= WINDOW_MIN_S:
            starts[i] = start
    return starts, stretch


def has_window(controller_time_s: Sequence[float]) -> bool:
    """Whether the recording holds at least one measurement window. Pure."""
    return any(start >= 0 for start in _window_starts(controller_time_s)[0])


def covered_s(controller_time_s: Sequence[float]) -> float:
    """The time the recording covers by the controller's clock: the sum of its forward steps, so
    that a clock that was set back in the middle does not shorten (or make negative) what was
    recorded. Pure."""
    return sum(b - a for a, b in itertools.pairwise(controller_time_s) if b > a)


def _median_interval_s(controller_time_s: Sequence[float]) -> float:
    steps = [b - a for a, b in itertools.pairwise(controller_time_s) if b > a]
    return statistics.median(steps) if steps else 0.0


def _best_shift(
    speed: list[float],
    rate: list[float],
    moving: list[bool],
    valid: list[bool],
    stretch: list[int],
) -> tuple[int, float]:
    """The shift with the smallest cost, and the largest difference at it (tools.md 11)."""
    count = len(speed)
    rows = [i for i in range(count) if valid[i]]
    best_key: tuple[float, int] | None = None
    best_shift = 0
    for k in range(SHIFT_MIN_ROWS, SHIFT_MAX_ROWS + 1):
        total = 0.0
        used = 0
        for i in rows:
            m = i + k
            if m < 0 or m >= count or not valid[m] or stretch[m] != stretch[i]:
                continue
            if not (moving[i] or moving[m]):
                continue
            total += abs(speed[m] - rate[i])
            used += 1
        if used == 0:
            continue
        key = (total / used, abs(k))
        if best_key is None or key < best_key:
            best_key = key
            best_shift = k
    largest = 0.0
    for i in rows:
        m = i + best_shift
        if m < 0 or m >= count or not valid[m] or stretch[m] != stretch[i]:
            continue
        if moving[i] or moving[m]:
            largest = max(largest, abs(speed[m] - rate[i]))
    return best_shift, largest


def measure(
    controller_time_s: Sequence[float],
    q_deg: Sequence[Sequence[float]],
    qd_deg_s: Sequence[Sequence[float]],
) -> tuple[JointFigures, ...]:
    """The figures of the six joints. ``q_deg[j][i]`` and ``qd_deg_s[j][i]`` are joint ``j``
    (0 to 5) in row ``i``. Pure: no I/O."""
    count = len(controller_time_s)
    starts, stretch = _window_starts(controller_time_s)
    windows = [i for i in range(count) if starts[i] >= 0]
    interval_s = _median_interval_s(controller_time_s)
    figures: list[JointFigures] = []
    for j in range(JOINTS):
        prefix = [0.0] * (count + 1)
        for i in range(count):
            prefix[i + 1] = prefix[i] + qd_deg_s[j][i]
        speed = [0.0] * count
        rate = [0.0] * count
        moving = [False] * count
        valid = [False] * count
        ratios: list[float] = []
        opposite = 0
        for i in windows:
            s = starts[i]
            speed[i] = (prefix[i + 1] - prefix[s]) / (i - s + 1)
            rate[i] = (q_deg[j][i] - q_deg[j][s]) / (controller_time_s[i] - controller_time_s[s])
            valid[i] = True
            if abs(rate[i]) >= MOVING_MIN_RATE_DEG_S:
                moving[i] = True
                ratios.append(abs(speed[i]) / abs(rate[i]))
                if speed[i] * rate[i] < 0:
                    opposite += 1
        reported = max((abs(speed[i]) for i in windows), default=0.0)
        measured = max((abs(rate[i]) for i in windows), default=0.0)
        if ratios:
            shift, largest = _best_shift(speed, rate, moving, valid, stretch)
            delay: float | None = shift * interval_s * _MS_PER_S
            shift_rows: int | None = shift
        else:
            largest = max((abs(speed[i] - rate[i]) for i in windows), default=0.0)
            delay = None
            shift_rows = None
        figures.append(
            JointFigures(
                reported_up_to_deg_s=reported,
                measured_up_to_deg_s=measured,
                largest_difference_deg_s=largest,
                typical_ratio=statistics.median(ratios) if ratios else None,
                opposite_windows=opposite,
                moved=bool(ratios),
                delay_ms=delay,
                shift_rows=shift_rows,
            )
        )
    return tuple(figures)


def _joint_number(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if not 1 <= value <= JOINTS:
        raise argparse.ArgumentTypeError(f"must be from 1 to {JOINTS}")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="check_speeds",
        description="Say whether the joint speeds a recording reports agree with its angles.",
    )
    modes = parser.add_subparsers(dest="mode", required=True)
    still = modes.add_parser("still", help="the arm was at rest during the recording")
    still.add_argument("recording", type=Path, help="CSV file made with the Record panel")
    moving = modes.add_parser("moving", help="one joint was moving during the recording")
    moving.add_argument("recording", type=Path, help="CSV file made with the Record panel")
    moving.add_argument("--joint", type=_joint_number, required=True, metavar="N", help="1 to 6")
    return parser


class _Refused(Exception):
    pass


@dataclass(frozen=True, slots=True)
class _Recording:
    controller_time_s: list[float]
    host_time_s: list[float]
    q_deg: list[list[float]]
    qd_deg_s: list[list[float]]


def _read(path: Path) -> _Recording:
    try:
        with path.open(encoding="utf-8", newline="") as handle:
            reader = csv.reader(handle)
            header = next(reader, None)
            if header is None:
                raise _Refused(f"{path.name} is empty.")
            index = {name: n for n, name in enumerate(header)}
            missing = [name for name in _COLUMNS if name not in index]
            if missing:
                raise _Refused(
                    f"{path.name} has no column {missing[0]}. "
                    "Use a file made with the Record panel."
                )
            rows: list[list[float]] = []
            for line_number, cells in enumerate(reader, start=2):
                if not cells:
                    continue
                values: list[float] = []
                for name in _COLUMNS:
                    n = index[name]
                    try:
                        value = float(cells[n])
                    except IndexError, ValueError:
                        shown = cells[n] if n < len(cells) else ""
                        raise _Refused(
                            f"{path.name} line {line_number}: {name} is {shown!r}, not a number."
                        ) from None
                    if not math.isfinite(value):
                        raise _Refused(f"{path.name} line {line_number}: {name} is not finite.")
                    values.append(value)
                rows.append(values)
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        raise _Refused(f"{path} cannot be read: {reason}.") from None
    if len(rows) < 2:
        raise _Refused(f"{path.name} has fewer than two rows. Record for longer.")
    column = {name: n for n, name in enumerate(_COLUMNS)}

    def pick(stem: str) -> list[list[float]]:
        return [[row[column[f"{stem}_j{j}"]] for row in rows] for j in range(1, JOINTS + 1)]

    return _Recording(
        controller_time_s=[row[0] / _MS_PER_S for row in rows],
        host_time_s=[row[1] for row in rows],
        q_deg=pick("q_actual_deg"),
        qd_deg_s=pick("qd_actual_deg_s"),
    )


def _line(joint: int, figures: JointFigures, verdict: str) -> str:
    ratio = "n/a" if figures.typical_ratio is None else f"{figures.typical_ratio:.2f}"
    if figures.delay_ms is None:
        delay = "n/a"
    else:
        whole_ms = round(figures.delay_ms)
        delay = f"leads by {-whole_ms} ms" if whole_ms < 0 else f"trails by {whole_ms} ms"
    return (
        f"J{joint}: reported up to {figures.reported_up_to_deg_s:.3f} deg/s, "
        f"measured up to {figures.measured_up_to_deg_s:.3f} deg/s, "
        f"largest difference {figures.largest_difference_deg_s:.3f} deg/s, "
        f"typical ratio {ratio}, opposite {figures.opposite_windows}, {delay}: {verdict}"
    )


def _still_verdict(figures: JointFigures) -> str:
    ok = (
        figures.reported_up_to_deg_s <= STILL_LIMIT_DEG_S
        and figures.measured_up_to_deg_s <= STILL_LIMIT_DEG_S
    )
    return "ok" if ok else "NOT STILL"


def _moving_verdict(figures: JointFigures, is_target: bool) -> str:
    if not is_target:
        return "MOVED" if figures.moved else "did not move"
    if not figures.moved:
        return "DID NOT MOVE"
    ratio = figures.typical_ratio
    delay = figures.delay_ms
    difference_limit = DIFFERENCE_BASE_DEG_S + DIFFERENCE_FRACTION * figures.measured_up_to_deg_s
    ok = (
        ratio is not None
        and RATIO_MIN <= ratio <= RATIO_MAX
        and figures.opposite_windows == 0
        and delay is not None
        and abs(delay) <= DELAY_LIMIT_MS + _DELAY_EPSILON_MS
        and figures.largest_difference_deg_s <= difference_limit
    )
    return "ok" if ok else "DIFFERENT"


def _check_speeds(argv: Sequence[str] | None) -> int:
    wrong = check_python()
    if wrong is not None:
        return wrong
    options = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    try:
        recording = _read(options.recording)
    except _Refused as refusal:
        say(str(refusal))
        return EXIT_FAILED
    controller_s = covered_s(recording.controller_time_s)
    name = options.recording.name
    if controller_s < MIN_RECORDING_S:
        say(
            f"{name} covers only {controller_s:.3f} s by the controller's clock: nothing can "
            f"be measured. Record for at least {MIN_RECORDING_S:.0f} s."
        )
        return EXIT_FAILED
    if not has_window(recording.controller_time_s):
        say(
            f"{name} has no stretch of {WINDOW_MIN_S} to {WINDOW_S} s between rows to measure "
            "over: nothing can be measured. Check the recording."
        )
        return EXIT_FAILED
    figures = measure(recording.controller_time_s, recording.q_deg, recording.qd_deg_s)
    host_s = recording.host_time_s[-1] - recording.host_time_s[0]
    say(
        f"{len(recording.controller_time_s)} rows, {controller_s:.3f} s by the controller's "
        f"clock, {host_s:.3f} s by the host's clock."
    )
    passed = True
    for joint, joint_figures in enumerate(figures, start=1):
        if options.mode == "still":
            verdict = _still_verdict(joint_figures)
            passed = passed and verdict == "ok"
        else:
            verdict = _moving_verdict(joint_figures, joint == options.joint)
            passed = passed and verdict in ("ok", "did not move")
        say(_line(joint, joint_figures, verdict))
    say(f"Result: {'PASS' if passed else 'FAIL'}")
    return EXIT_OK if passed else EXIT_FAILED


def main(argv: Sequence[str] | None = None, *, run: Runner | None = None) -> int:
    """Run the tool and return its exit code (``tools.md`` 1 and 11). ``run`` is unused: this
    tool starts no other program."""
    del run
    return guard("check_speeds", lambda: _check_speeds(argv))


if __name__ == "__main__":
    raise SystemExit(main())
