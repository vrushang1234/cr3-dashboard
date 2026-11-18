"""Helpers for the `check_speeds` tests: CSV text, a reference measurement, a runner.

The reference measurement is written from `docs/architecture/tools.md` section 11 and does not
use the tool's code. It works in integer-like milliseconds on purpose: the tool divides by 1000.
"""

from __future__ import annotations

import contextlib
import io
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


@dataclass(frozen=True)
class Figures:
    reported: float
    measured: float
    diff: float
    ratio: float | None
    opposite: int
    moved: bool


def reference(rows: Sequence[Row]) -> list[Figures]:
    """tools.md 11, "The measurement", written out plainly."""
    t = [float(r[0]) for r in rows]
    n = len(rows)
    best_v = [0.0] * 6
    best_rate = [0.0] * 6
    best_diff = [0.0] * 6
    ratios: list[list[float]] = [[] for _ in range(6)]
    opposite = [0] * 6
    first_of_run = 0
    for i in range(n):
        if i > 0 and t[i] < t[i - 1]:
            first_of_run = i
        s = i
        while s - 1 >= first_of_run and t[i] - t[s - 1] <= 200.0:
            s -= 1
        span_s = (t[i] - t[s]) / 1000.0
        if span_s < 0.19:
            continue
        for j in range(6):
            speeds = [rows[k][3][j] for k in range(s, i + 1)]
            mean_v = sum(abs(v) for v in speeds) / len(speeds)
            signed = sum(speeds) / len(speeds)
            delta = rows[i][2][j] - rows[s][2][j]
            rate = abs(delta) / span_s
            best_v[j] = max(best_v[j], mean_v)
            best_rate[j] = max(best_rate[j], rate)
            best_diff[j] = max(best_diff[j], abs(mean_v - rate))
            if rate >= 0.3:
                ratios[j].append(mean_v / rate)
                if (signed > 0 and delta < 0) or (signed < 0 and delta > 0):
                    opposite[j] += 1
    return [
        Figures(
            best_v[j],
            best_rate[j],
            best_diff[j],
            statistics.median(ratios[j]) if ratios[j] else None,
            opposite[j],
            bool(ratios[j]),
        )
        for j in range(6)
    ]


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
    r"opposite (\d+): (.+)"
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
    return Report(code, text, first, [m[7] for m in matches], matches, lines[7])
