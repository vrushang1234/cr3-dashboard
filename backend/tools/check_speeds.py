"""Check the reported joint speeds of a recording: ``python -m backend.tools.check_speeds``.

Specified in ``docs/architecture/tools.md`` section 11 (BOARD.md rulings 72 and 107). The tool
reads one CSV file made with the Record panel and nothing else: no robot, no server, no lock.
"""

import argparse
import csv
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
DIFFERENCE_LIMIT_DEG_S: Final = 0.25
RATIO_MIN: Final = 0.8
RATIO_MAX: Final = 1.25
WINDOW_S: Final = 0.2
WINDOW_MIN_S: Final = 0.19
_MS_PER_S: Final = 1000.0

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


def measure(
    controller_time_s: Sequence[float],
    q_deg: Sequence[Sequence[float]],
    qd_deg_s: Sequence[Sequence[float]],
) -> tuple[JointFigures, ...]:
    """The figures of the six joints. ``q_deg[j][i]`` and ``qd_deg_s[j][i]`` are joint ``j``
    (0 to 5) in row ``i``. Pure: no I/O."""
    count = len(controller_time_s)
    reported_up_to = [0.0] * JOINTS
    measured_up_to = [0.0] * JOINTS
    largest_diff = [0.0] * JOINTS
    ratios: list[list[float]] = [[] for _ in range(JOINTS)]
    opposite = [0] * JOINTS
    segment = 0  # the first row of the current run of non-decreasing controller time
    start = 0
    for i in range(count):
        if i > 0 and controller_time_s[i] < controller_time_s[i - 1]:
            segment = i
        start = max(start, segment)
        while controller_time_s[i] - controller_time_s[start] > WINDOW_S:
            start += 1
        span_s = controller_time_s[i] - controller_time_s[start]
        if span_s < WINDOW_MIN_S:
            continue
        for j in range(JOINTS):
            speeds = qd_deg_s[j][start : i + 1]
            mean_v = sum(abs(v) for v in speeds) / len(speeds)
            signed = sum(speeds) / len(speeds)
            delta_deg = q_deg[j][i] - q_deg[j][start]
            rate = abs(delta_deg) / span_s
            reported_up_to[j] = max(reported_up_to[j], mean_v)
            measured_up_to[j] = max(measured_up_to[j], rate)
            largest_diff[j] = max(largest_diff[j], abs(mean_v - rate))
            if rate >= MOVING_MIN_RATE_DEG_S:
                ratios[j].append(mean_v / rate)
                if signed * delta_deg < 0:
                    opposite[j] += 1
    return tuple(
        JointFigures(
            reported_up_to_deg_s=reported_up_to[j],
            measured_up_to_deg_s=measured_up_to[j],
            largest_difference_deg_s=largest_diff[j],
            typical_ratio=statistics.median(ratios[j]) if ratios[j] else None,
            opposite_windows=opposite[j],
            moved=bool(ratios[j]),
        )
        for j in range(JOINTS)
    )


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
    return (
        f"J{joint}: reported up to {figures.reported_up_to_deg_s:.3f} deg/s, "
        f"measured up to {figures.measured_up_to_deg_s:.3f} deg/s, "
        f"largest difference {figures.largest_difference_deg_s:.3f} deg/s, "
        f"typical ratio {ratio}, opposite {figures.opposite_windows}: {verdict}"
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
    ok = (
        figures.largest_difference_deg_s <= DIFFERENCE_LIMIT_DEG_S
        and ratio is not None
        and RATIO_MIN <= ratio <= RATIO_MAX
        and figures.opposite_windows == 0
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
    figures = measure(recording.controller_time_s, recording.q_deg, recording.qd_deg_s)
    controller_s = recording.controller_time_s[-1] - recording.controller_time_s[0]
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
