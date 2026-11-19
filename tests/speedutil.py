"""Helpers for the `check_speeds` tests: CSV text, a reference measurement, a runner.

The reference measurement is written from `docs/architecture/tools.md` section 11 and does not
use the tool's code. It works in integer-like milliseconds on purpose: the tool divides by 1000.
"""

from __future__ import annotations

import contextlib
import io
import itertools
import re
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from backend.core.recording import CSV_COLUMNS
from backend.tools import check_speeds

HEADER = [name for name, _ in CSV_COLUMNS]
REQUIRED = (
    "controller_time_ms",
    "host_time_s",
    *(f"q_actual_deg_j{j}" for j in range(1, 7)),
    *(f"qd_actual_deg_s_j{j}" for j in range(1, 7)),
)
REST_Q = (10.0, 20.0, 30.0, 40.0, 50.0, 60.0)

# one row: controller time in ms, host time in s, six angles, six reported speeds
Row = tuple[float, float, Sequence[float], Sequence[float]]


def csv_text(rows: Sequence[Row], header: Sequence[str] = HEADER) -> str:
    """CSV text with the recorder's real header; the columns the tool does not read hold 0."""
    values = dict.fromkeys(header, "0")
    lines = [",".join(header)]
    for ctrl_ms, host_s, q, qd in rows:
        values["controller_time_ms"] = repr(float(ctrl_ms))
        values["host_time_s"] = repr(float(host_s))
        for j in range(6):
            values[f"q_actual_deg_j{j + 1}"] = repr(float(q[j]))
            values[f"qd_actual_deg_s_j{j + 1}"] = repr(float(qd[j]))
        lines.append(",".join(values[name] for name in header))
    return "\n".join(lines) + "\n"


def write_csv(path: Path, rows: Sequence[Row], header: Sequence[str] = HEADER) -> Path:
    path.write_text(csv_text(rows, header), encoding="utf-8", newline="")
    return path


JointFn = Callable[
    [float], tuple[float, float]
]  # seconds from the start -> (angle, reported speed)


def make_rows(
    count: int,
    *,
    step_ms: float = 7.0,
    start_ms: float = 1_000_000.0,
    joints: dict[int, JointFn] | None = None,
    times_ms: Sequence[float] | None = None,
    host_s: Callable[[int], float] | None = None,
) -> list[Row]:
    """Rows from per-joint functions of time (joint numbers 1 to 6); the other joints rest.

    7 ms steps by default: 200 ms is then never an exact multiple of the step, so which rows a
    window holds does not depend on how a 0.2 s span rounds in floating point."""
    rows: list[Row] = []
    for i in range(count):
        ctrl = times_ms[i] if times_ms is not None else start_ms + i * step_ms
        t_s = (ctrl - (times_ms[0] if times_ms is not None else start_ms)) / 1000.0
        q = list(REST_Q)
        qd = [0.0] * 6
        for joint, fn in (joints or {}).items():
            angle, speed = fn(t_s)
            q[joint - 1] = REST_Q[joint - 1] + angle
            qd[joint - 1] = speed
        host = host_s(i) if host_s is not None else i * step_ms / 1000.0
        rows.append((ctrl, host, q, qd))
    return rows


def constant(rate_deg_s: float, reported_deg_s: float | None = None) -> JointFn:
    """Angle changing at `rate_deg_s` (signed); reported speed `reported_deg_s` (default: true)."""
    reported = rate_deg_s if reported_deg_s is None else reported_deg_s
    return lambda t: (rate_deg_s * t, reported)


SHIFT_MIN_ROWS = -25
SHIFT_MAX_ROWS = 50


@dataclass(frozen=True)
class Figures:
    reported: float  # the largest |signed window mean of the reported speed|
    measured: float  # the largest |rate|
    diff: float  # the largest difference (at the chosen shift for a joint that moved)
    ratio: float | None
    opposite: int
    moved: bool
    shift: int | None = None  # rows; positive when the reported speed trails
    delay_ms: float | None = None  # shift times the median interval between rows
    cost: float | None = None  # the cost at the chosen shift
    costs: dict[int, float] | None = None  # the cost of every shift that has any rows


def covered_ms(times_ms: Sequence[float]) -> float:
    """tools.md 11 "Input": the sum of the clock's forward steps."""
    return sum(b - a for a, b in itertools.pairwise(times_ms) if b > a)


def median_interval_ms(times_ms: Sequence[float]) -> float:
    """The median time between rows (forward steps; the spec does not say what a backward step
    counts as, and the tests do not depend on it)."""
    steps = [b - a for a, b in itertools.pairwise(times_ms) if b > a]
    return statistics.median(steps)


def reference(
    rows: Sequence[Row],
    joints: Sequence[int] = (1, 2, 3, 4, 5, 6),
    *,
    pair_across_jumps: bool = False,
    all_rows_in_cost: bool = False,
) -> list[Figures]:
    """tools.md 11 written out plainly, in milliseconds. Every joint is returned; the joints
    not in `joints` are left at zero (a speed-up for the property tests). The two keyword flags
    switch the specification's rules OFF (pairing across a jump of the clock; the "at least one of
    the two is a moving window" condition) so that a test can show that its case would give a
    different answer without the rule."""
    t = [float(r[0]) for r in rows]
    n = len(rows)
    # the window of every row: its first row s, or None; the stretch of the clock it is in
    starts: list[int | None] = [None] * n
    stretch = [0] * n
    first_of_run = 0
    run = 0
    for i in range(n):
        if i > 0 and t[i] < t[i - 1]:
            first_of_run = i
            run += 1
        stretch[i] = run
        s = i
        while s - 1 >= first_of_run and t[i] - t[s - 1] <= 200.0:
            s -= 1
        if (t[i] - t[s]) / 1000.0 >= 0.19:
            starts[i] = s
    out: list[Figures] = []
    interval = median_interval_ms(t) if n > 1 else 0.0
    for j in range(6):
        if (j + 1) not in joints:
            out.append(Figures(0.0, 0.0, 0.0, None, 0, False))
            continue
        speed: dict[int, float] = {}
        rate: dict[int, float] = {}
        for i in range(n):
            s = starts[i]
            if s is None:
                continue
            speed[i] = sum(rows[k][3][j] for k in range(s, i + 1)) / (i - s + 1)
            rate[i] = (rows[i][2][j] - rows[s][2][j]) / ((t[i] - t[s]) / 1000.0)
        moving = {i for i in rate if abs(rate[i]) >= 0.3}
        reported = max((abs(v) for v in speed.values()), default=0.0)
        measured = max((abs(v) for v in rate.values()), default=0.0)
        ratios = [abs(speed[i]) / abs(rate[i]) for i in sorted(moving)]
        opposite = sum(1 for i in moving if speed[i] * rate[i] < 0)
        if not moving:
            diff = max((abs(speed[i] - rate[i]) for i in rate), default=0.0)
            out.append(Figures(reported, measured, diff, None, 0, False))
            continue
        best: tuple[float, int] | None = None
        costs: dict[int, float] = {}
        for k in range(SHIFT_MIN_ROWS, SHIFT_MAX_ROWS + 1):
            terms = [
                abs(speed[i + k] - rate[i])
                for i in rate
                if i + k in rate
                and (pair_across_jumps or stretch[i + k] == stretch[i])
                and (all_rows_in_cost or i in moving or i + k in moving)
            ]
            if terms:
                costs[k] = sum(terms) / len(terms)
                key = (costs[k], abs(k))
                if best is None or key < best:
                    best = key
                    best_k = k
        assert best is not None
        diffs = [
            abs(speed[i + best_k] - rate[i])
            for i in rate
            if i + best_k in rate
            and (pair_across_jumps or stretch[i + best_k] == stretch[i])
            and (all_rows_in_cost or i in moving or i + best_k in moving)
        ]
        out.append(
            Figures(
                reported,
                measured,
                max(diffs),
                statistics.median(ratios),
                opposite,
                True,
                best_k,
                best_k * interval,
                best[0],
                costs,
            )
        )
    return out


def has_window(times_ms: Sequence[float]) -> bool:
    """Whether any row has a window (tools.md 11: 0.19 s to 0.2 s, in one stretch)."""
    t = list(times_ms)
    first = 0
    for i in range(len(t)):
        if i > 0 and t[i] < t[i - 1]:
            first = i
        s = i
        while s - 1 >= first and t[i] - t[s - 1] <= 200.0:
            s -= 1
        if (t[i] - t[s]) / 1000.0 >= 0.19:
            return True
    return False


def moving_ok(fig: Figures) -> bool:
    """The four conditions of `moving --joint N` for a joint that moved."""
    return bool(
        fig.moved
        and fig.ratio is not None
        and 0.8 <= fig.ratio <= 1.25
        and fig.opposite == 0
        and fig.delay_ms is not None
        and abs(fig.delay_ms) <= 200.0
        and fig.diff <= 0.25 + 0.1 * fig.measured
    )


def trapezoid(
    top_deg_s: float,
    ramp_s: float = 0.3,
    total_s: float = 3.0,
    *,
    start_s: float = 0.5,
    delay_s: float = 0.0,
    scale: float = 1.0,
) -> JointFn:
    """A jog: speed ramps up over `ramp_s`, cruises, ramps down (`total_s` in all, from
    `start_s`). The angle is exact. The reported speed is `scale` times the true speed, `delay_s`
    late (negative: early)."""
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

    return lambda t: (angle(t - start_s), scale * speed(t - start_s - delay_s))


def run_tool(argv: Sequence[str]) -> tuple[int, str, str]:
    """`check_speeds.main(argv)` -> (exit code, stdout, stderr); an argparse exit is caught."""
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = check_speeds.main(list(argv))
        except SystemExit as exit_:
            code = exit_.code if isinstance(exit_.code, int) else 1
    return code, out.getvalue(), err.getvalue()


JOINT_LINE = re.compile(
    r"J(\d): reported up to (-?\d+\.\d{3}) deg/s, measured up to (-?\d+\.\d{3}) deg/s, "
    r"largest difference (-?\d+\.\d{3}) deg/s, typical ratio (n/a|-?\d+\.\d{2}), "
    r"opposite (\d+), (n/a|trails by -?\d+ ms|leads by \d+ ms): (.+)"
)
FIRST_LINE = re.compile(r"(\d+) rows, (-?\d+\.\d{3}) s by the controller's clock, (-?\d+\.\d{3}) s")


@dataclass(frozen=True)
class Report:
    code: int
    text: str
    first: re.Match[str]
    verdicts: list[str]
    lines: list[re.Match[str]]
    result: str

    def figures(self, joint: int) -> tuple[float, float, float, str, int]:
        m = self.lines[joint - 1]
        return (float(m[2]), float(m[3]), float(m[4]), m[5], int(m[6]))

    def delay_ms(self, joint: int) -> int | None:
        """The delay as a signed whole number of ms (positive: trails), None for n/a."""
        word = self.lines[joint - 1][7]
        if word == "n/a":
            return None
        number = int(re.search(r"-?\d+", word)[0])  # type: ignore[index]
        return -number if word.startswith("leads") else number


def check(argv: Sequence[str]) -> Report:
    """Run the tool and check the shape of its output (tools.md 11 "Output")."""
    code, text, err = run_tool(argv)
    assert err == ""
    assert text.isascii()
    assert "Traceback" not in text
    lines = text.splitlines()
    assert len(lines) == 8, text
    first = FIRST_LINE.match(lines[0])
    assert first, lines[0]
    matches = []
    for n in range(1, 7):
        m = JOINT_LINE.fullmatch(lines[n])
        assert m, lines[n]
        assert int(m[1]) == n
        matches.append(m)
    assert lines[7] in ("Result: PASS", "Result: FAIL")
    assert code == (0 if lines[7] == "Result: PASS" else 1), text
    return Report(code, text, first, [m[8] for m in matches], matches, lines[7])
