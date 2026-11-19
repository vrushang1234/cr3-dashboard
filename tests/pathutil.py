"""Helpers for the `check_path` tests: CSV text with the recorder's real header, recordings of a
straight move and of a held pose, an independent reference measurement, a runner.

The reference measurement is written from `docs/architecture/tools.md` section 12 and does not
use the tool's code. It reads the CSV text itself, and keeps the time stamps as exact integers of
milliseconds, so that "the first 0.25 s" is an exact comparison.
"""

from __future__ import annotations

import contextlib
import csv
import io
import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from backend.core.recording import CSV_COLUMNS
from backend.tools import check_path

HEADER = [name for name, _ in CSV_COLUMNS]
REQUIRED = (
    "controller_time_ms",
    "tcp_x_mm",
    "tcp_y_mm",
    "tcp_z_mm",
    "drag_status",
    *(f"q_actual_deg_j{j}" for j in range(1, 7)),
)
REST_Q = (10.0, 20.0, 30.0, 40.0, 50.0, 60.0)
Vec = tuple[float, float, float]
REST_WINDOW_MS = 250  # ruling 119(b): the rest windows are the first and the last 0.25 s

# one row: controller time in ms, tool position, drag_status, six angles
Row = tuple[float, Vec, float, Sequence[float]]


def _text(value: float, fmt: Callable[[float], str]) -> str:
    return str(int(value)) if float(value).is_integer() and fmt is repr else fmt(value)


def csv_text(
    rows: Sequence[Row],
    header: Sequence[str] = HEADER,
    fmt: Callable[[float], str] = repr,
    newline: str = "\n",
) -> str:
    """CSV text with the recorder's real header; the columns the tool does not read hold 0.
    Time stamps are written as integers (as the recorder does) when `fmt` is `repr`."""
    values = dict.fromkeys(header, "0")
    lines = [",".join(header)]
    for ctrl_ms, tcp, drag, q in rows:
        values["controller_time_ms"] = (
            str(int(ctrl_ms)) if float(ctrl_ms).is_integer() else repr(ctrl_ms)
        )
        for name, value in zip(("tcp_x_mm", "tcp_y_mm", "tcp_z_mm"), tcp, strict=True):
            values[name] = fmt(float(value))
        values["drag_status"] = _text(drag, repr)
        for j in range(6):
            values[f"q_actual_deg_j{j + 1}"] = fmt(float(q[j]))
        lines.append(",".join(values[name] for name in header))
    return newline.join(lines) + newline


def write_csv(
    path: Path,
    rows: Sequence[Row],
    header: Sequence[str] = HEADER,
    fmt: Callable[[float], str] = repr,
    newline: str = "\n",
) -> Path:
    path.write_bytes(csv_text(rows, header, fmt, newline).encode("utf-8"))
    return path


def four_places(value: float) -> str:
    """The recorder's own format for positions and angles (`format_row`: `.4f`)."""
    return f"{value:.4f}"


# -- recordings ---------------------------------------------------------------------------------


def times_ms(
    count: int, step_ms: int = 8, start_ms: int = 1_000_000, jitter: Sequence[int] | None = None
) -> list[int]:
    """`count` time stamps `step_ms` apart (plus `jitter[i]` ms on step i, when given)."""
    out = [start_ms]
    for i in range(count - 1):
        out.append(out[-1] + step_ms + (jitter[i % len(jitter)] if jitter else 0))
    return out


def smoothstep(u: float) -> float:
    return u * u * (3.0 - 2.0 * u)


def line_rows(
    a: Vec,
    b: Vec,
    *,
    rest_s: float = 0.5,
    move_s: float = 2.0,
    step_ms: int = 8,
    start_ms: int = 1_000_000,
    bend: Callable[[float], Vec] | None = None,
    steps: Sequence[int] | None = None,
) -> list[Row]:
    """Rest at `a` for `rest_s`, a smooth move to `b` in `move_s`, rest at `b` for `rest_s`.
    `bend(u)` is added to the position of a moving row at the fraction `u` of the move.
    `steps` (ms) replaces the constant step with a repeating list of steps."""
    total_ms = round((2 * rest_s + move_s) * 1000)
    rows: list[Row] = []
    t = 0
    i = 0
    while t <= total_ms:
        local_s = t / 1000.0
        if local_s <= rest_s:
            pos = a
        elif local_s >= rest_s + move_s:
            pos = b
        else:
            u = (local_s - rest_s) / move_s
            s = smoothstep(u)
            pos = (
                a[0] + s * (b[0] - a[0]),
                a[1] + s * (b[1] - a[1]),
                a[2] + s * (b[2] - a[2]),
            )
            if bend is not None:
                d = bend(u)
                pos = (pos[0] + d[0], pos[1] + d[1], pos[2] + d[2])
        rows.append((start_ms + t, pos, 0.0, REST_Q))
        t += steps[i % len(steps)] if steps else step_ms
        i += 1
    return rows


def held_rows(
    seconds: float,
    *,
    pos: Vec = (100.0, 200.0, 300.0),
    drag: float = 1.0,
    step_ms: int = 8,
    start_ms: int = 1_000_000,
    q: Sequence[float] = REST_Q,
) -> list[Row]:
    """A pose held in drag mode for `seconds` (the last row at exactly that many seconds)."""
    count = round(seconds * 1000) // step_ms + 1
    return [(start_ms + i * step_ms, pos, drag, q) for i in range(count)]


def with_row(rows: Sequence[Row], index: int, **changes: object) -> list[Row]:
    """`rows` with row `index` changed: `ms`, `tcp`, `drag`, `q`."""
    ms, tcp, drag, q = rows[index]
    new: Row = (
        changes.get("ms", ms),  # type: ignore[arg-type]
        changes.get("tcp", tcp),  # type: ignore[arg-type]
        changes.get("drag", drag),  # type: ignore[arg-type]
        changes.get("q", q),  # type: ignore[arg-type]
    )
    out = list(rows)
    out[index] = new
    return out


# -- running the tool -----------------------------------------------------------------------------


def run_tool(argv: Sequence[str]) -> tuple[int, str, str]:
    """`check_path.main(argv)` -> (exit code, stdout, stderr); an argparse exit is caught."""
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = check_path.main(list(argv))
        except SystemExit as exit_:
            code = exit_.code if isinstance(exit_.code, int) else 1
    return code, out.getvalue(), err.getvalue()


@dataclass(frozen=True)
class Report:
    code: int
    text: str
    lines: list[str]
    result: str  # PASS or FAIL

    def numbers(self, line: int) -> list[float]:
        return [float(x) for x in re.findall(r"-?\d+\.\d+|-?\d+", self.lines[line])]


def check(argv: Sequence[str]) -> Report:
    """Run the tool on a recording that is accepted and check the shape of its output
    (tools.md 12 "Output and exit codes")."""
    code, text, err = run_tool(argv)
    assert err == ""
    assert text.isascii()
    assert "Traceback" not in text
    lines = text.splitlines()
    assert len(lines) >= 2, text
    assert lines[-1] in ("Result: PASS", "Result: FAIL"), text
    assert code == (0 if lines[-1] == "Result: PASS" else 1), text
    assert not any(line.startswith("Result:") for line in lines[:-1])
    return Report(code, text, lines, lines[-1].split()[-1])


def refused(argv: Sequence[str]) -> str:
    """Run the tool on a recording it must refuse: exit 1, ONE plain line, no result line."""
    code, text, err = run_tool(argv)
    assert err == ""
    assert code == 1, text
    assert text.isascii()
    assert "Traceback" not in text
    lines = text.splitlines()
    assert len(lines) == 1, text
    assert not lines[0].startswith("Result:")
    assert "PASS" not in lines[0]
    return lines[0]


# -- the reference measurement ------------------------------------------------------------------


@dataclass(frozen=True)
class LineRef:
    rows: int
    move_mm: float
    deviation_mm: float
    near_max_percents: list[float]  # u as a percentage, of every row within 1e-6 mm of the maximum


@dataclass(frozen=True)
class DriftRef:
    window_rows: int
    covered_s: float
    move_mm: float
    joint_deg: float
    joint: int


def read_columns(text: str) -> tuple[list[int], list[Vec], list[float], list[list[float]]]:
    """Time stamps (exact ms), positions, drag_status and angles, read from CSV text."""
    reader = csv.reader(io.StringIO(text))
    header = next(reader)
    index = {name: n for n, name in enumerate(header)}
    ms: list[int] = []
    tcp: list[Vec] = []
    drag: list[float] = []
    q: list[list[float]] = []
    for cells in reader:
        if not cells:
            continue
        ms.append(round(float(cells[index["controller_time_ms"]])))
        tcp.append(
            (
                float(cells[index["tcp_x_mm"]]),
                float(cells[index["tcp_y_mm"]]),
                float(cells[index["tcp_z_mm"]]),
            )
        )
        drag.append(float(cells[index["drag_status"]]))
        q.append([float(cells[index[f"q_actual_deg_j{j}"]]) for j in range(1, 7)])
    return ms, tcp, drag, q


def mean3(points: Sequence[Vec]) -> Vec:
    n = len(points)
    return (
        math.fsum(p[0] for p in points) / n,
        math.fsum(p[1] for p in points) / n,
        math.fsum(p[2] for p in points) / n,
    )


def sub(p: Vec, q: Vec) -> Vec:
    return (p[0] - q[0], p[1] - q[1], p[2] - q[2])


def norm(p: Vec) -> float:
    return math.sqrt(p[0] * p[0] + p[1] * p[1] + p[2] * p[2])


def dot(p: Vec, q: Vec) -> float:
    return p[0] * q[0] + p[1] * q[1] + p[2] * q[2]


def reference_line(text: str) -> LineRef:
    """tools.md 12 `line`, steps 1 to 3, for a recording that is accepted (the rest rule of step 1
    is checked by the caller where it matters: here the recording is built to satisfy it)."""
    ms, tcp, _, _ = read_columns(text)
    first = [tcp[i] for i in range(len(ms)) if ms[i] - ms[0] <= REST_WINDOW_MS]
    last = [tcp[i] for i in range(len(ms)) if ms[-1] - ms[i] <= REST_WINDOW_MS]
    a = mean3(first)
    b = mean3(last)
    ab = sub(b, a)
    length = norm(ab)
    devs: list[float] = []
    us: list[float] = []
    for p in tcp:
        u = min(1.0, max(0.0, dot(sub(p, a), ab) / (length * length)))
        foot = (a[0] + u * ab[0], a[1] + u * ab[1], a[2] + u * ab[2])
        devs.append(norm(sub(p, foot)))
        us.append(u)
    worst = max(devs)
    near = [us[i] * 100.0 for i, d in enumerate(devs) if d >= worst - 1e-6]
    return LineRef(len(ms), length, worst, near)


def reference_rest_range_mm(text: str, *, start: bool) -> float:
    """The largest range of any coordinate in the first (or last) 0.25 s (step 1)."""
    ms, tcp, _, _ = read_columns(text)
    if start:
        window = [tcp[i] for i in range(len(ms)) if ms[i] - ms[0] <= REST_WINDOW_MS]
    else:
        window = [tcp[i] for i in range(len(ms)) if ms[-1] - ms[i] <= REST_WINDOW_MS]
    return max(max(p[k] for p in window) - min(p[k] for p in window) for k in range(3))


def reference_drift(text: str) -> DriftRef:
    """tools.md 12 `drift`, step 3, for a recording that is accepted."""
    ms, tcp, _, q = read_columns(text)
    window = [i for i in range(len(ms)) if ms[i] - ms[0] <= 10_000]
    move = max(norm(sub(tcp[i], tcp[0])) for i in window)
    changes = [max(abs(q[i][j] - q[0][j]) for i in window) for j in range(6)]
    worst = max(range(6), key=lambda j: changes[j])
    return DriftRef(len(window), (ms[-1] - ms[0]) / 1000.0, move, changes[worst], worst + 1)


def reference_window_spans_ms(text: str) -> list[int]:
    """The time spanned by the rows of the first and of the last 0.25 s (0 for a window of one
    row): the tool's guard refuses a window under 0.19 s (ruling 119(b))."""
    ms, _, _, _ = read_columns(text)
    first = [t for t in ms if t - ms[0] <= REST_WINDOW_MS]
    last = [t for t in ms if ms[-1] - t <= REST_WINDOW_MS]
    return [first[-1] - first[0], last[-1] - last[0]]
